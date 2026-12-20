"""Cross the actual SIP and MCP transports with two loopback SIP endpoints on macOS."""

import argparse
import asyncio
import contextlib
import re
import socket
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import httpx2
from mcp import Client
from smoke import HOST, PHONE, ROOT, fixture, port, process, wait_for


def resumed_speech(folder):
    """The second sentence starts after the first was delivered to MCP."""
    rate = 16000
    path = fixture(folder, rate, 3.5, "Подготовь черновик.")
    with wave.open(str(path)) as source:
        first = source.readframes(source.getnframes() - 3 * rate)
    fixture(folder, rate, 1.4, "Но сначала проверь расписание и позвони мне завтра утром.")
    with wave.open(str(path)) as source:
        second = source.readframes(source.getnframes())
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(first + second + bytes(10 * rate))
    return path


def story(folder):
    """A natural pause inside a story should not elicit any sound."""
    import numpy as np

    rate = 16000

    def clause(text):
        path = fixture(folder, rate, 0, text)
        with wave.open(str(path)) as source:
            pcm = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        active = np.flatnonzero(np.abs(pcm) > 310)
        return pcm[active[0] : active[-1] + 1].tobytes()

    first = clause(
        "Вчера мы с друзьями долго гуляли по городу и смотрели на высокие деревья в парке."
    )
    second = clause("Карандаш я купил по дороге домой.")
    path = folder / "story-source.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(
            bytes(rate * 7) + first + bytes(2 * int(rate * 0.68)) + second + bytes(rate * 18)
        )
    return path


async def exercise(
    folder,
    url,
    peer,
    local,
    *,
    dispatcher=False,
    voice_model="",
    personal=False,
    personal_dispatcher=False,
    commands=False,
    replay=None,
):
    sys.path.insert(0, str(ROOT))
    from call_my_agent.speech import Speech

    monitor = Speech()
    async with (
        Client(url + "/mcp", read_timeout_seconds=55) as agent,
        httpx2.AsyncClient(timeout=45) as http,
    ):

        async def tool(name, **fields):
            result = await agent.call_tool(name, fields)
            if result.is_error:
                raise RuntimeError(result.content[0].text)
            return result.structured_content

        async def until(status, *, turn=None, timeout=20):
            async with asyncio.timeout(timeout):
                while True:
                    state = (await http.get(url + "/api/state")).json()
                    call = state["call"] or {}
                    if call.get("status") == status and (turn is None or call["turn"] == turn):
                        return call
                    await asyncio.sleep(0.05)

        async def remote_hangup(name, phone):
            # Verify the peer got the server's BYE before the context manager
            # quits pjsua. Server-side "received" alone cannot prove that.
            log = folder / f"{name}.log"
            async with asyncio.timeout(3):
                while True:
                    output = log.read_text(errors="replace")
                    if "Call 0 is DISCONNECTED" in output:
                        assert re.search(r"RX \d+ bytes Request msg BYE/", output)
                        assert re.search(r"TX \d+ bytes Response msg 200/BYE/", output)
                        print("Desk received SIP BYE and acknowledged it:", name)
                        return
                    # A blank CLI line flushes redirected stdio without sending SIP.
                    phone.stdin.write(b"\n")
                    phone.stdin.flush()
                    await asyncio.sleep(0.1)

        @contextlib.contextmanager
        def telephone(name, button=None, wav=None):
            log = folder / f"{name}.log"
            destination = [f"sip:{button}@{HOST}:{local}"] if button is not None else []
            playback = ["--auto-play", "--play-file=" + str(wav)] if wav else []
            with (
                log.open("wb") as output,
                process(
                    PHONE,
                    "--null-audio",
                    "--no-color",
                    "--no-tcp",
                    "--ip-addr=" + HOST,
                    "--bound-addr=" + HOST,
                    "--id=sip:101@" + HOST,
                    f"--local-port={peer}",
                    "--clock-rate=16000",
                    *(
                        ["--dis-codec=PCMU", "--dis-codec=PCMA"]
                        if personal or personal_dispatcher
                        else []
                    ),
                    "--auto-answer=200",
                    "--no-vad",
                    "--no-tones",
                    "--rtp-port=0",
                    "--auto-rec",
                    "--rec-file=" + str(folder / f"{name}.wav"),
                    *playback,
                    *destination,
                    stdin=subprocess.PIPE,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                ) as phone,
            ):
                try:
                    yield phone
                    phone.stdin.write(b"q\n")
                    phone.stdin.flush()
                    phone.wait(6)
                except BaseException:
                    print(log.read_text(errors="replace")[-1600:])
                    raise
            assert "G722" in log.read_text()
            with wave.open(str(folder / f"{name}.wav")) as audio:
                assert audio.getnframes() > audio.getframerate()
                assert audio.getframerate() == 16000 and audio.getnchannels() == 1
                frames = audio.readframes(audio.getnframes())
                if name == "replay":
                    replay.check(frames)
                    print("Heard at the desk:", monitor.recognize(frames).lower())
                    return
                if name == "story":
                    import numpy as np

                    received = np.frombuffer(frames, dtype="<i2")
                    # Exclude the greeting and the nine seconds of trailing
                    # silence in the fixture, which include the final answer.
                    with wave.open(str(wav)) as source:
                        end = source.getnframes() - 9 * source.getframerate()
                    middle = received[16000 * 4 : end]
                    assert np.max(np.abs(middle)) < 1500, "Agent interrupted a story"
                if name in {
                    "hangup",
                    "conditional",
                    "followup",
                    "create",
                    "return",
                    "personal-hangup",
                }:
                    import numpy as np

                    # Decode the short farewell on its own. CTC sometimes
                    # loses a word after the long silent gap between turns.
                    rate = audio.getframerate()
                    boundary = 3 * rate * 2
                    farewell = frames[-boundary:]
                    samples = np.frombuffer(farewell, dtype="<i2").astype("int32")
                    active = np.flatnonzero(np.abs(samples) > 210)
                    assert active.size, "Silent farewell"
                    tail = (len(samples) - active[-1] - 1) / rate
                    print("Trailing audio after farewell, seconds", round(tail, 3))
                    assert tail >= 0.2, "Farewell cut short"
                    heard = " ".join(
                        monitor.recognize(part).lower() for part in (frames[:-boundary], farewell)
                    )
                else:
                    heard = monitor.recognize(frames).lower()
                print("Heard at the desk:", heard)
                expected = {
                    "personal": ("линия", "проект", "запи", "карандаш"),
                    "personal-zero": ("диктор", "запомнил", "лини", "связи"),
                    "personal-hangup": ("диктор", "связи"),
                    "dispatch": ("вера", "запомнила", "лини", "связи"),
                    "transfer": ("вера", "лини", "связи"),
                    "hangup": ("слушаю", "связи"),
                    "conditional": ("слушаю", "связи"),
                    "followup": ("могу", "трубку", "связи"),
                    "create": ("линии", "связи"),
                    "return": ("лини", "связи"),
                    "story": ("линия", "связи"),
                    "resumed": ("обе", "связи"),
                    "inbound": ("линия", "проверю", "связи"),
                    "outbound": ("цифр", "пока"),
                    "echo": ("услышал",),
                    "callback": ("результат", "связи"),
                }
                assert all(word in heard for word in expected[name]), heard
                if name == "resumed":
                    assert "банан" not in heard and "апельсин" not in heard, heard

        def keys(phone, value):
            phone.stdin.write(f"#\n{value}\n".encode())
            phone.stdin.flush()

        async def check_pickup():
            call = await until("connected")
            assert call["number"] == "5" and call["device"] == "desk"
            pickup_ms = round((call["picked"] - call["started"]) * 1000)
            print(f"Desk to agent pickup in {pickup_ms} ms")
            assert pickup_ms >= 390, pickup_ms

        line = await tool("bind_line", button=5, label="Тест звонка")
        key = line["line_key"]

        async def read():
            return await tool("receive_message", line_key=key, wait_seconds=22)

        async def say(msg, phrase, end=False):
            result = await tool(
                "acknowledge_message",
                line_key=key,
                message_id=msg["message_id"],
                response=phrase,
                end_call=end,
            )
            assert result["live"] is True, result

        if personal_dispatcher:
            base = url + "/api/admin"
            initial = (await http.get(base)).json()
            assert not initial["dispatcher"]["ready"]
            assert any(v["id"] == "personal" and v["dispatcher"] for v in initial["voices"])
            headers = {"X-Call-My-Agent": "admin", "X-CMA-Config": initial["config"]}
            chosen = {"name": "Диктор", "voice": "personal", "enabled": True, "gender": "male"}
            response = await http.post(base + "/dispatcher", json=chosen, headers=headers)
            assert response.is_success, response.text[:120]
            assert response.json()["dispatcher"]["engine"] == "personal"
            assert response.json()["preferences"] == initial["preferences"]
            wav = fixture(folder, 16000, 4.6, "Запомни, что я люблю чай.")
            with wave.open(str(wav), "rb") as source:
                data = source.readframes(source.getnframes())
            with wave.open(str(wav), "wb") as recording:
                recording.setparams((1, 2, 16000, 0, "NONE", ""))
                recording.writeframes(data + bytes(38 * 32000))
            with telephone("personal-zero", 0, wav) as phone:
                call = await until("connected", turn=0)
                assert call["source"] == "dispatcher" and call["number"] == "0"
                result = await until("connected", turn=1)
                assert result["source"] == "dispatcher"
                notes = (await http.get(url + "/api/dispatcher")).json()["notes"]
                assert len(notes) == 1 and "чай" in notes[0]["text"].lower()
                await asyncio.sleep(2.4)
                keys(phone, "5")
                transferred = await until("connected", turn=2)
                assert transferred["source"] == "inbox" and transferred["number"] == "5"
                await asyncio.sleep(4.0)
                keys(phone, "*")
                back = await until("connected", turn=3)
                assert back["source"] == "dispatcher" and back["agent"] == "Диктор"
                await asyncio.sleep(4.2)
                keys(phone, "#")
                end = await until("received", turn=4)
                assert end["id"] == call["id"] and end["end_call"]
                await remote_hangup("personal-zero", phone)
            q = (await http.get(url + "/api/quality")).json()["last_call"]
            print("Media", q)
            assert q["playout_underruns"] == 0 and q["codec"].upper() == "G722", q
            wav = fixture(folder, 16000, 4.6, "Ты умеешь завершать вызов? Если да, то сделай это.")
            with telephone("personal-hangup", 0, wav) as phone:
                call = await until("connected", turn=0)
                assert call["source"] == "dispatcher"
                end = await until("received", turn=1)
                assert end["id"] == call["id"] and end["end_call"]
                await remote_hangup("personal-hangup", phone)
            monitor.close()
            return

        if personal:
            if replay:
                assert monitor.personal and monitor.personal.greeting("Линия 5. Говорите.")
            r = await http.post(
                url + "/api/preferences",
                json={"voice": "personal", "speed": 1, "pause": 1, "adaptive": True},
            )
            assert r.is_success, r.text[:90]
            assert r.json()["preferences"]["voice"] == "personal"
            if replay:
                state = (await http.get(url + "/api/state")).json()
                (route,) = state["lines"]
                assert route["number"] == "5" and not route["direct"]
                async with replay.serve(monitor.cache, route["id"]):
                    with telephone("replay", 5) as phone:
                        await check_pickup()
                        await asyncio.sleep(3.5)
                        keys(phone, "8#")
                        msg = await read()
                        assert msg["text"] == "8" and msg["method"] == "keypad"
                        await say(msg, "Воспроизведи синтетическую реплику.", end=True)
                        await until("received", turn=1, timeout=45)
                        await asyncio.sleep(0.5)
                q = (await http.get(url + "/api/quality")).json()["last_call"]
                print("Media", q)
                assert q["playout_underruns"] == 0 and q["codec"].upper() == "G722", q
                monitor.close()
                return
            for voice_input in (False, True):
                recording = fixture(folder, 16000, 4.2, "Проверка связи.") if voice_input else None
                with telephone("personal", 5, recording) as phone:
                    await check_pickup()
                    if voice_input:
                        msg = await read()
                        assert msg["method"] == "voice" and "связи" in msg["text"].lower()
                        await say(msg, "Я на связи.")
                        await until("connected", turn=1)
                        await asyncio.sleep(3.0)
                    else:
                        await asyncio.sleep(3.5)
                    keys(phone, "8#")
                    msg = await read()
                    assert msg["method"] == "keypad" and msg["text"] == "8", msg
                    end_turn = 2 if voice_input else 1
                    started = asyncio.get_running_loop().time()
                    await say(
                        msg,
                        "Проект выставки готов. На первом этаже откроется зал с морскими пейзажами. "
                        "На втором этаже можно послушать запись экскурсии и сделать набросок. "
                        "Захватите с собой карандаш.",
                        end=True,
                    )
                    await until("connected", turn=end_turn)
                    ready = asyncio.get_running_loop().time() - started
                    print(f"First PCM available after {ready:.3f} s")
                    await until("received", turn=end_turn, timeout=35)
                    await asyncio.sleep(0.6)
                q = (await http.get(url + "/api/quality")).json()["last_call"]
                print("Media", q)
                assert q["playout_underruns"] == 0 and q["codec"].upper() == "G722", q
            monitor.close()
            return

        if commands:
            headers = {"X-Call-My-Agent": "dispatcher"}
            base = url + "/api/dispatcher"
            profile = {"enabled": True, "name": "Вера", "voice": "F5"}
            result = await http.post(base + "/profile", json=profile, headers=headers)
            result.raise_for_status()
            assert not result.json()["ready"]
            for name, phrase in [
                ("hangup", "Вера, заверши вызов, пожалуйста."),
                ("conditional", "Ты умеешь завершать вызов? Если да, то сделай это."),
                ("followup", "Ты умеешь завершать вызов?"),
                ("create", "Создай линию три с названием Работа."),
                ("return", "Переключи меня на пятую линию, пожалуйста."),
            ]:
                wav = fixture(folder, 16000, 3.2, phrase)
                with wave.open(str(wav)) as recording:
                    data = recording.readframes(recording.getnframes())
                if name == "followup":
                    wav = fixture(folder, 16000, 5.0, "Если можешь, то сделай это.")
                    with wave.open(str(wav)) as recording:
                        data += recording.readframes(recording.getnframes())
                with wave.open(str(wav), "wb") as recording:
                    recording.setparams((1, 2, 16000, 0, "NONE", ""))
                    recording.writeframes(data + bytes(25 * 32000))
                with telephone(name, 0, wav) as phone:
                    call = await until("connected", turn=0)
                    assert call["source"] == "dispatcher"
                    next_turn = await until("connected", turn=1)
                    if name in {"hangup", "conditional"}:
                        assert next_turn["end_call"], "Voice hangup was not understood"
                    elif name == "followup":
                        assert not next_turn["end_call"], "A capability question ended the call"
                        assert (await until("connected", turn=2))["end_call"]
                    elif name == "create":
                        assert len((await http.get(base)).json()["lines"]) == 1
                        await asyncio.sleep(3.4)
                        keys(phone, "1")
                        await until("connected", turn=2)
                        lines = (await http.get(base)).json()["lines"]
                        assert [(row["number"], row["unpaired"]) for row in lines] == [
                            ("3", True),
                            ("5", False),
                        ], lines
                        assert "работ" in lines[0]["label"].casefold(), lines
                        await asyncio.sleep(4.7)
                        keys(phone, "#")
                    else:
                        assert next_turn["source"] == "inbox" and next_turn["transferred"]
                        # The desk accepts * only after the greeting and the listening cue.
                        await asyncio.sleep(5)
                        keys(phone, "*")
                        back = await until("connected", turn=2)
                        assert back["source"] == "dispatcher" and back["number"] == "0"
                        await asyncio.sleep(2.7)
                        keys(phone, "#")
                    ended = await until("received")
                    assert ended["id"] == call["id"] and ended["end_call"]
                    await remote_hangup(name, phone)
                    print("Dispatcher loopback", name, "OK")
            monitor.close()
            return

        if dispatcher or voice_model:
            # Never read a developer's DeepSeek key or call the provider.
            headers = {"X-Call-My-Agent": "dispatcher"}
            base = url + "/api/dispatcher"
            res = await http.post(base + "/key", json={"key": ""}, headers=headers)
            assert not res.json()["ready"]
            for name, command, voice in (
                ("dispatch", "Запомни, что я люблю чай.", "mia" if voice_model else "F5"),
                ("transfer", "Вера, соедини с пятой линией.", "sofi" if voice_model else "F5"),
            ):
                profile = {"enabled": True, "name": "Вера", "voice": voice}
                if voice_model:
                    profile["voice_model"] = voice_model
                res = await http.post(base + "/profile", json=profile, headers=headers)
                res.raise_for_status()
                assert res.json()["profile"]["voice"] == voice
                assert res.json()["profile"]["voice_model"] == voice_model
                wav = fixture(folder, 16000, 4.2, command)
                with wave.open(str(wav)) as recorded:
                    data = recorded.readframes(recorded.getnframes())
                with wave.open(str(wav), "wb") as out:
                    out.setparams((1, 2, 16000, 0, "NONE", ""))
                    out.writeframes(data + bytes(20 * 32000))
                with telephone(name, 0, wav) as phone:
                    call = await until("connected", turn=0)
                    assert call["source"] == "dispatcher" and call["number"] == "0"
                    result = await until("connected", turn=1)
                    if name == "dispatch":
                        notes = (await http.get(base)).json()["notes"]
                        assert len(notes) == 1 and "чай" in notes[0]["text"].lower(), notes
                        assert "чай" not in str(result).lower()
                        await asyncio.sleep(2.2)
                        keys(phone, "5")
                        result = await until("connected", turn=2)
                    assert result["id"] == call["id"] and result["number"] == "5", result
                    assert result["source"] == "inbox" and result["device"] == "desk"
                    await asyncio.sleep(3.6)
                    keys(phone, "7#")
                    msg = await read()
                    assert msg["text"] == "7" and not msg["question"], msg
                    await say(msg, "Принято. До связи!", end=True)
                    await until("received")
                    print("Private dispatcher to MCP, same SIP call:", name, "OK")
            monitor.close()
            return

        with telephone("story", 5, story(folder)):
            await check_pickup()
            msg = await read()
            body = msg["text"].lower()
            print("Uninterrupted story:", body)
            assert "друзьями" in body and "карандаш" in body and "домой" in body
            await say(msg, "Я услышал рассказ. До связи!", end=True)
            await until("received")

        with telephone("resumed", 5, resumed_speech(folder)):
            await check_pickup()
            fragment = await read()
            assert "черновик" in fragment["text"].lower(), fragment
            await asyncio.sleep(1.35)
            progress = await tool(
                "speak_progress", line_key=key, message_id=fragment["message_id"], text="Банан."
            )
            assert progress["status"] == "accepted"
            await asyncio.sleep(0.45)
            await say(fragment, "Апельсин. Пока!", end=True)
            complete = await read()
            assert complete["message_id"] != fragment["message_id"]
            words = complete["text"].lower()
            assert "черновик" in words and "завтра" in words, complete
            print("Caller continued during progress and final reply:", words)
            await say(complete, "Я услышал обе части. До связи!", end=True)
            await until("received")
            state = (await http.get(url + "/api/state")).json()
            assert not state["lines"][0]["has_response"] and not state["lines"][0]["pending"]

        wav = fixture(folder, 16000, 3.8)
        pending = asyncio.create_task(read())
        await asyncio.sleep(0.25)
        with telephone("inbound", 5, wav) as phone:
            await check_pickup()
            msg = await pending
            assert msg["method"] == "voice" and "черновик" in msg["text"].lower(), msg
            print("Dial 5, automatic voice reply", msg["text"])
            progress = await tool(
                "speak_progress",
                line_key=key,
                message_id=msg["message_id"],
                text="Сейчас проверю расписание.",
            )
            assert progress["status"] == "accepted"
            await asyncio.sleep(0.85)
            await say(msg, "Через сколько минут?")
            await until("connected", turn=1)
            await asyncio.sleep(2.6)
            keys(phone, "12*3#")
            msg = await read()
            assert msg["method"] == "keypad" and msg["text"] == "13", msg
            await say(msg, "Договорились. До связи!", end=True)
            await until("received", turn=2)
            print("Same desk call, keypad answer and final spoken goodbye OK")

        with telephone("outbound") as phone:
            await asyncio.sleep(0.5)
            task = asyncio.create_task(
                tool(
                    "call_user",
                    line_key=key,
                    question="Выбери цифру.",
                    timeout_seconds=30,
                )
            )
            await until("connected")
            await asyncio.sleep(2.6)
            keys(phone, "7#")
            answer = await task
            assert answer["reply"] == "7" and answer["device"] == "desk", answer
            await say(answer, "Принято. Пока!", end=True)
            await until("received", turn=1)
            print("MCP call to phone with automatic hangup OK")

        with telephone("echo", 0) as phone:
            await until("connected")
            keys(phone, "4#")
            result = await until("answered", turn=1)
            assert result["reply"] == "4"
            print("Dial 0 for local echo OK")

        pending = asyncio.create_task(read())
        await asyncio.sleep(0.15)
        with telephone("callback", 5) as phone:
            await check_pickup()
            await asyncio.sleep(2.6)
            keys(phone, "7#")
            item = await pending
            assert item["text"] == "7"
            keys(phone, "*")
            await until("queued")
            await asyncio.sleep(0.5)
            ack = await tool(
                "acknowledge_message",
                line_key=key,
                message_id=item["message_id"],
                response="Результат уже готов. Подробный отчёт я оставил в чате. Спасибо и до связи!",
                end_call=True,
            )
            assert ack["callback"]
            result = await until("received")
            assert result["source"] == "callback"
            print("DTMF callback with a multi-part reply OK")
        monitor.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dispatcher", action="store_true")
    mode.add_argument("--commands", action="store_true")
    mode.add_argument("--personal", action="store_true")
    mode.add_argument("--personal-dispatcher", action="store_true")
    mode.add_argument(
        "--replay",
        nargs=2,
        metavar=("WAV", "TIMINGS"),
        help="Replay synthetic PCM from the paired PC, without waking its GPU",
    )
    mode.add_argument("--qwen", dest="voice_model", action="store_const", const="qwen")
    mode.add_argument("--voice-model", choices=["qwen", "qwen-large", "voxcpm2", "omnivoice"])
    args = parser.parse_args()
    if args.voice_model:
        sys.path.insert(0, str(ROOT))
        from call_my_agent.speech.voices import references

        if not {"mia", "sofi"} <= references().keys():
            parser.error(
                "This model test requires local Mia and Sofi clips. Use --dispatcher for F5."
            )
    replay = None
    if args.replay:
        from paired_replay import Replay

        replay = Replay(*args.replay)
    if not PHONE.exists():
        subprocess.run([ROOT / "sip/build.sh", "--test-phone"], check=True)
    web = port()
    peer, local = port(socket.SOCK_DGRAM), port(socket.SOCK_DGRAM)
    url = f"http://{HOST}:{web}"
    with (
        tempfile.TemporaryDirectory() as temp,
        process("./cma", "serve", "--port", str(web), data_dir=temp) as server,
    ):
        assert not wait_for(server, url)["desk"]
        desk = [ROOT / "cma", "desk", "--port", str(web)]
        attach = [*desk, HOST, "--sip-port", str(peer), "--listen-port", str(local)]
        subprocess.run(attach, check=True)
        assert wait_for(server, url)["desk"]
        asyncio.run(
            exercise(
                Path(temp),
                url,
                peer,
                local,
                dispatcher=args.dispatcher,
                commands=args.commands,
                personal=args.personal or bool(replay),
                personal_dispatcher=args.personal_dispatcher,
                replay=replay,
                voice_model=args.voice_model or "",
            )
        )
        subprocess.run([*desk, "off"], check=True)
        assert not wait_for(server, url)["desk"]


if __name__ == "__main__":
    main()
