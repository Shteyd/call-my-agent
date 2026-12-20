// One local SIP handset. PJSIP owns the dialogue and RTP, Python owns the
// conversation. Control lines and length-prefixed 16 kHz s16le PCM travel over
// inherited pipes. No audio devices, system services or temporary recordings.
#include <pjsua2.hpp>
#include <pjsip.h>
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <fcntl.h>
#include <iostream>
#include <memory>
#include <mutex>
#include <sstream>
#include <unistd.h>

namespace {
using Clock = std::chrono::steady_clock;
volatile std::sig_atomic_t stopped = 0;
constexpr size_t bytesPerSecond = 16000 * 2;
// Keep every offset aligned to a whole signed 16-bit sample.
constexpr size_t padding = 8 * (bytesPerSecond / 50);
constexpr size_t separation = bytesPerSecond / 10;

bool hasPcm(const std::string &op) {
    return op == "PLAY" || op == "NOTE" || op == "BEGIN" || op == "MORE" || op == "LAST" ||
           op == "STREAM" || op == "CHUNK";
}

struct Port final : pj::AudioMediaPort {
    std::mutex lock;
    pj::ByteVector prompt, recording;
    size_t offset = 0;
    bool playing = false, listen = false, played = false, expectReply = false;
    bool pending = false, resumeAfterNote = false;
    unsigned underruns = 0, longestGapMs = 0;
    Clock::time_point previous{};

    Port() {
        pj::MediaFormatAudio fmt;
        fmt.init(PJMEDIA_FORMAT_PCM, 16000, 1, 20000, 16);
        createPort("call-my-agent", fmt);
        recording.reserve(bytesPerSecond / 2);
    }

    ~Port() override { detachCallbacks(); }

    void play(const char *pcm, size_t size, const std::string &op) {
        std::lock_guard<std::mutex> guard(lock);
        if (op == "MORE" || op == "LAST" || op == "CHUNK") {
            if (!pending) return; // Interrupted by a key or hangup.
        } else {
            // Python keeps listening through the first part of the lead-in
            // on a live voice turn. Initial greetings still need all 160 ms.
            resumeAfterNote = op == "NOTE" && listen;
            recording.clear();
            prompt.assign(listen ? bytesPerSecond / 25 : padding, 0);
            offset = 0;
            previous = {};
        }
        // Chunks of a single utterance must be contiguous. Only sentence
        // boundaries (BEGIN/MORE) have a deliberate pause before the next.
        const bool stream = op == "STREAM" || op == "CHUNK";
        pending = stream || op == "BEGIN" || op == "MORE";
        prompt.insert(prompt.end(), pcm, pcm + size);
        if (!stream) prompt.insert(prompt.end(), pending ? separation : padding, 0);
        playing = true;
        expectReply = op != "NOTE";
        listen = played = false;
    }

    void pause() {
        std::lock_guard<std::mutex> guard(lock);
        pending = playing = listen = played = resumeAfterNote = false;
        recording.clear();
    }

    // Never block a media callback on the pipe or a speech model.
    void onFrameRequested(pj::MediaFrame &frame) override {
        frame.type = PJMEDIA_FRAME_TYPE_AUDIO;
        frame.buf.assign(frame.size, 0);
        std::lock_guard<std::mutex> guard(lock);
        if (!playing) return;
        auto now = Clock::now();
        if (previous != Clock::time_point{}) {
            auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(now - previous);
            longestGapMs = std::max(longestGapMs, static_cast<unsigned>(ms.count()));
        }
        previous = now;
        if (offset == prompt.size() && pending) {
            ++underruns;
            return;
        }
        size_t n = std::min<size_t>(frame.size, prompt.size() - offset);
        std::copy_n(prompt.begin() + offset, n, frame.buf.begin());
        offset += n;
        if (offset == prompt.size() && !pending) {
            playing = false;
            played = expectReply;
            listen = expectReply || resumeAfterNote;
        }
    }

    void onFrameReceived(pj::MediaFrame &frame) override {
        std::lock_guard<std::mutex> guard(lock);
        if (!listen || frame.type != PJMEDIA_FRAME_TYPE_AUDIO) return;
        if (recording.size() < bytesPerSecond)
            recording.insert(recording.end(), frame.buf.begin(), frame.buf.end());
    }

    void flush(const std::string &tag) {
        pj::ByteVector pcm;
        bool notify;
        {
            std::lock_guard<std::mutex> guard(lock);
            notify = played;
            played = false;
            if (recording.size() >= 3 * (bytesPerSecond / 50)) recording.swap(pcm);
        }
        if (notify) std::cout << "PLAYED " << tag << std::endl;
        if (pcm.empty()) return;
        std::cout << "PCM " << tag << " " << pcm.size() << "\n";
        std::cout.write(reinterpret_cast<char *>(pcm.data()), pcm.size());
        std::cout.flush();
    }
};

struct Session final : pj::Call {
    std::string tag;
    bool answered = false, closed = false;
    std::unique_ptr<Port> port;
    Clock::time_point nextStats{};
    std::string report;

    Session(pj::Account &account, std::string id, int callId = PJSUA_INVALID_ID)
        : pj::Call(account, callId), tag(std::move(id)) {}

    void onCallState(pj::OnCallStateParam &) override {
        auto state = getInfo().state;
        if (state == PJSIP_INV_STATE_CONFIRMED) answered = true;
        if (state == PJSIP_INV_STATE_DISCONNECTED) closed = true;
    }

    void onDtmfDigit(pj::OnDtmfDigitParam &event) override {
        if (answered && event.digit.size() == 1 &&
            event.digit.find_first_of("0123456789*#") != std::string::npos)
            std::cout << "KEY " << tag << " " << event.digit << std::endl;
    }

    void onCallTransferRequest(pj::OnCallTransferRequestParam &event) override {
        event.statusCode = PJSIP_SC_FORBIDDEN;
    }

    void onCallReplaceRequest(pj::OnCallReplaceRequestParam &event) override {
        event.statusCode = PJSIP_SC_FORBIDDEN;
    }

    void sample() {
        if (!port) return;
        try {
            auto info = getStreamInfo(0);
            auto stats = getStreamStat(0);
            auto &tx = stats.rtcp.txStat;
            auto &rx = stats.rtcp.rxStat;
            // Loss and jitter for our outbound sound come from the peer's
            // RTCP reports. No such report is distinct from a report of zero.
            std::ostringstream row;
            row << "MEDIA " << tag << ' ' << info.codecName << ' ' << tx.pkt << ' '
                << tx.updateCount << ' ' << tx.loss << ' ' << tx.jitterUsec.mean << ' '
                << tx.jitterUsec.max << ' ' << rx.pkt << ' ' << rx.loss << ' '
                << rx.jitterUsec.mean << ' ' << rx.jitterUsec.max << ' ' << rx.reorder << ' '
                << stats.jbuf.discard;
            report = row.str();
        } catch (const pj::Error &) {
            // Teardown can release the RTP stream before the final sample.
        }
    }

    void reportStats() {
        if (report.empty() || !port) return;
        unsigned gaps, longest;
        {
            std::lock_guard<std::mutex> guard(port->lock);
            gaps = port->underruns;
            longest = port->longestGapMs;
        }
        std::cout << report << ' ' << gaps << ' ' << longest << std::endl;
    }

    void close(int code = 0) {
        if (closed) return;
        sample();
        if (port) port->pause();
        pj::CallOpParam end;
        if (code) end.statusCode = static_cast<pjsip_status_code>(code);
        hangup(end);
    }

    void update() {
        if (!answered || closed || !hasMedia()) return;
        if (!port) {
            auto media = getAudioMedia(-1);
            port = std::make_unique<Port>();
            port->startTransmit(media);
            media.startTransmit(*port);
            std::cout << "UP " << tag << std::endl;
        }
        port->flush(tag);
        auto now = Clock::now();
        if (now >= nextStats) {
            sample();
            nextStats = now + std::chrono::seconds(1);
        }
    }
};

struct Phone final : pj::Account {
    std::unique_ptr<Session> call;
    std::string peer, local, target;
    unsigned sequence = 0;

    void onIncomingCall(pj::OnIncomingCallParam &event) override {
        // Use the transport source, never the self-declared From header.
        auto *rx = static_cast<pjsip_rx_data *>(event.rdata.pjRxData);
        auto *uri = rx->msg_info.msg->line.req.uri;
        std::string button;
        if (PJSIP_URI_SCHEME_IS_SIP(uri)) {
            auto *sip = static_cast<pjsip_sip_uri *>(pjsip_uri_get_uri(uri));
            if (sip->user.slen == 1) button.assign(sip->user.ptr, 1);
        }
        int error = 0;
        if (peer != rx->pkt_info.src_name) error = PJSIP_SC_FORBIDDEN;
        else if (call) error = PJSIP_SC_BUSY_HERE;
        else if (button.size() != 1 || button[0] < '0' || button[0] > '9')
            error = PJSIP_SC_NOT_FOUND;
        if (error) {
            Session rejected(*this, "", event.callId);
            rejected.close(error);
            return;
        }
        auto tag = "i" + std::to_string(++sequence);
        call = std::make_unique<Session>(*this, tag, event.callId);
        pj::CallOpParam ring;
        ring.statusCode = PJSIP_SC_RINGING;
        call->answer(ring);
        std::cout << "IN " << tag << " " << button << std::endl;
    }

    void command(const std::string &op, const std::string &tag, unsigned value, const char *pcm) {
        if (op == "DIAL") {
            if (call) {
                std::cout << "END " << tag << std::endl;
                return;
            }
            call = std::make_unique<Session>(*this, tag);
            pj::CallOpParam params(true);
            params.opt.videoCount = 0;
            std::string digit = std::to_string(value);
            params.txOption.localUri = "\"Line " + digit + "\" <sip:" + digit + "@" + local + ">";
            try {
                call->makeCall(target, params);
            } catch (const pj::Error &err) {
                std::cerr << err.info() << std::endl;
                call->closed = true;
            }
        } else if (call && !call->closed && call->tag == tag) {
            if (op == "DROP") call->close(value);
            else if (op == "PICK") {
                pj::CallOpParam accept(true);
                accept.statusCode = PJSIP_SC_OK;
                accept.opt.videoCount = 0;
                call->answer(accept);
            } else if (hasPcm(op) && call->port)
                call->port->play(pcm, value, op);
            else if (op == "PAUSE" && call->port) call->port->pause();
        }
    }

    void update() {
        if (!call) return;
        if (call->closed) {
            call->reportStats();
            std::cout << "END " << call->tag << std::endl;
            call.reset();
        } else call->update();
    }
};

void serve(pj::Endpoint &ep, char **args) {
    pj::TransportConfig udp;
    udp.boundAddress = udp.publicAddress = args[1];
    udp.port = std::stoi(args[2]);
    auto id = ep.transportCreate(PJSIP_TRANSPORT_UDP, udp);
    ep.libStart();
    ep.audDevManager().setNullDev();

    for (auto &codec : ep.codecEnum2()) {
        auto name = codec.codecId;
        bool wide = name.find("G722/") == 0;
        bool narrow = name.find("PCMU/") == 0 || name.find("PCMA/") == 0;
        ep.codecSetPriority(name, wide ? 240 : narrow ? 150 : 0);
    }
    Phone phone;
    phone.local = ep.transportGetInfo(id).localName;
    phone.peer = args[3];
    phone.target = "sip:101@" + phone.peer + ":" + args[4];
    pj::AccountConfig config;
    config.idUri = "\"Call My Agent\" <sip:101@" + phone.local + ">";
    config.mediaConfig.transportConfig.boundAddress = args[1];
    config.mediaConfig.transportConfig.publicAddress = args[1];
    config.mediaConfig.transportConfig.port = 0;
    phone.create(config);
    fcntl(STDIN_FILENO, F_SETFL, O_NONBLOCK);
    std::cout << "READY " << phone.local << std::endl;
    std::string data;
    char buf[65536];
    while (!stopped && std::cout.good()) {
        ep.libHandleEvents(15);
        phone.update();
        ssize_t n;
        while ((n = read(STDIN_FILENO, buf, sizeof(buf))) > 0) data.append(buf, n);
        if (n == 0 || (errno != EAGAIN && errno != EINTR)) break;
        for (;;) {
            auto eol = data.find('\n');
            if (eol == std::string::npos) break;
            std::istringstream row(data.substr(0, eol));
            std::string op, tag;
            unsigned value = 0;
            row >> op >> tag >> value;
            size_t length = hasPcm(op) ? value : 0;
            if (length > 120 * bytesPerSecond) throw std::runtime_error("Prompt too long");
            if (data.size() < eol + 1 + length) break;
            phone.command(op, tag, value, data.data() + eol + 1);
            data.erase(0, eol + 1 + length);
        }
    }
    if (phone.call) {
        phone.call->close();
        for (int i = 0; i < 20 && !phone.call->closed; ++i) ep.libHandleEvents(20);
        phone.call.reset();
    }
    phone.shutdown();
}
} // namespace

int main(int argc, char **argv) {
    if (argc != 5) return 2;
    std::signal(SIGTERM, [](int) { stopped = 1; });
    std::signal(SIGINT, [](int) { stopped = 1; });
    std::signal(SIGPIPE, SIG_IGN);
    pj_log_set_level(0);
    pj::Endpoint ep;
    try {
        ep.libCreate();
        pj::EpConfig cfg;
        cfg.uaConfig.threadCnt = 0;
        cfg.uaConfig.mainThreadOnly = true;
        cfg.uaConfig.maxCalls = 1;
        cfg.medConfig.clockRate = 16000;
        cfg.medConfig.channelCount = 1;
        cfg.medConfig.noVad = true;
        cfg.logConfig.level = cfg.logConfig.consoleLevel = 0;
        ep.libInit(cfg);
        serve(ep, argv);
        ep.libDestroy();
    } catch (const pj::Error &err) {
        std::cerr << err.info() << std::endl;
        return 1;
    } catch (const std::exception &err) {
        std::cerr << err.what() << std::endl;
        return 1;
    }
}
