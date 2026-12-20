"""Two simulated local Orca sessions. Real CLI, MCP, speech, SIP, RTP and DTMF, all loopback."""

import contextlib
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

import httpx2
from smoke import HOST, PHONE, ROOT, fixture, port, process, wait_for

SKILL = ROOT / "skills" / "call-my-agent" / "scripts" / "phone"
STUB = """import json,sys
from pathlib import Path
args=sys.argv[1:]
assert args[0]=='agent' and args[-3:]==['--environment','local','--json']
assert args[2].startswith('orca_session_id:')
if args[1]=='show':
    result=dict(orcaSessionId=args[2].split(':')[1],places=[{}],kind='chat')
else:
    assert args[1]=='send' and args[4]=='--now'
    with Path(__file__).with_suffix('.log').open('a') as f:
        print(json.dumps(args[2:4]),file=f)
    result={'accepted':True}
print(json.dumps(dict(ok=True,result=result)))
"""


def exercise(folder):
    web, peer, local = port(), port(socket.SOCK_DGRAM), port(socket.SOCK_DGRAM)
    url = f"http://{HOST}:{web}"
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    stub = folder / "mock"
    # A shebang cannot quote Python paths containing spaces.
    stub.with_suffix(".py").write_text(STUB)
    stub.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$0.py" "$@"\n')
    stub.chmod(0o700)
    log = stub.with_suffix(".log")
    data = folder / "phone"
    server_args = [
        "./cma",
        "serve",
        "--port",
        str(web),
        "--listen-port",
        str(local),
        "--desk",
        HOST,
        "--sip-port",
        str(peer),
    ]

    def run(session, *args, background=False):
        cmd = [SKILL, *args, "--port", str(web)]
        env = dict(os.environ, ORCA_AGENT_SESSION_ID=session)
        if background:
            return subprocess.Popen(cmd, cwd=folder, env=env, stdout=subprocess.PIPE)
        return json.loads(subprocess.check_output(cmd, cwd=folder, env=env, timeout=10))

    @contextlib.contextmanager
    def telephone(name, *args):
        with (
            (folder / f"{name}.txt").open("wb") as out,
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
                "--auto-answer=200",
                "--no-tones",
                "--no-vad",
                "--rtp-port=0",
                "--auto-rec",
                "--rec-file=" + str(folder / f"{name}.wav"),
                *args,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=subprocess.STDOUT,
            ) as phone,
        ):
            time.sleep(0.4)
            assert phone.poll() is None

            def press(digits):
                phone.stdin.write(f"#\n{digits}\n".encode())
                phone.stdin.flush()

            yield press
            phone.stdin.write(b"q\n")
            phone.stdin.flush()
            phone.wait(6)

    def heard(name):
        import numpy as np

        sys.path.insert(0, str(ROOT))
        from call_my_agent.speech import Speech

        monitor = Speech()
        try:
            with wave.open(str(folder / f"{name}.wav")) as f:
                assert f.getframerate() == 16000
                pcm = f.readframes(f.getnframes())
                if name == "direct":
                    samples = np.frombuffer(pcm, dtype="<i2").astype("int32")
                    active = np.flatnonzero(np.abs(samples) > 210)
                    tail = (len(samples) - active[-1] - 1) / f.getframerate()
                    print("End of speech to last recorded frame, seconds", round(tail, 3))
                    assert tail >= 0.2
                text = monitor.recognize(pcm).lower()
                print("RTP", name, text)
                return text
        finally:
            monitor.close()

    with patch.dict(os.environ, ORCA_CLI_COMMAND=str(stub), CMA_ORCA_DIR=str(folder / "keys")):
        with (
            process(*server_args, data_dir=data) as server,
            httpx2.Client(base_url=url, trust_env=False) as http,
        ):
            assert wait_for(server, url)["desk"]

            def post(path, **kw):
                return http.post("/api/" + path, json=kw).raise_for_status().json()

            with (
                telephone("connect") as press,
                run(
                    first,
                    "connect",
                    "Корзина",
                    "--intro",
                    "Привет. Я проверяю корзину магазина.",
                    background=True,
                ) as cli,
            ):
                state = wait_for(server, url, "connected")
                assert state["call"]["device"] == "desk" and not state["lines"]
                time.sleep(5.8)
                press("6")
                result = json.loads(cli.communicate(timeout=16)[0])
                assert (result["status"], result["number"]) == ("connected", "6"), result
            intro = heard("connect")
            assert "корзин" in intro and ("шесть" in intro or "6" in intro)
            assert run(first, "connect", "Корзина")["status"] == "linked"
            with run(second, "connect", "База", background=True) as cli:
                cid = wait_for(server, url, "ringing")["call"]["id"]
                prefix = "calls/" + cid + "/"
                post(prefix + "pickup")
                post(prefix + "reply", reply="6", method="keypad")
                call = wait_for(server, url, "connected")["call"]
                assert "занята" in call["question"] and not call["end_call"]
                post(prefix + "reply", reply="4", method="keypad")
                post(
                    prefix + "shown",
                    response_id=wait_for(server, url, "connected")["call"]["response_id"],
                )
                assert json.loads(cli.communicate(timeout=4)[0])["number"] == "4"
            assert not log.exists()
            print("Two chats paired, occupied digit rejected, no message sent on pairing")
        # Reproduce a native restart where the HTTP socket was released before SIP.
        with (
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as previous,
            contextlib.ExitStack() as stack,
        ):
            previous.bind((HOST, local))
            server = stack.enter_context(process(*server_args, data_dir=data))
            time.sleep(1.3)
            assert server.poll() is None
            previous.close()
            lines = wait_for(server, url)["lines"]
            assert len(lines) == 2 and all(row["direct"] and not row["waiting"] for row in lines)
            assert run(first, "orca", "--status")["number"] == "6"
            assert run(second, "orca", "--status")["number"] == "4"
            wav = fixture(folder, 16000, 3.4)
            with telephone(
                "direct", "--auto-play", "--play-file=" + str(wav), f"sip:6@{HOST}:{local}"
            ) as press:
                state = wait_for(server, url, "waiting")
                mid = state["call"]["message_id"]
                for _ in range(120):
                    if log.exists() and log.stat().st_size:
                        break
                    time.sleep(0.03)
                msg = json.loads(log.read_text())
                assert (
                    msg[0] == "orca_session_id:" + first
                    and mid in msg[1]
                    and "черновик" in msg[1].lower()
                )
                assert (
                    run(first, "orca", "--progress", mid, "Сейчас проверю.")["status"] == "accepted"
                )
                reply = run(first, "orca", "--reply", mid, "Принято. Назовите цифру.")
                assert reply["live"] and "next" not in reply
                wait_for(server, url, "connected")
                time.sleep(3)
                press("7#")
                mid = wait_for(server, url, "waiting")["call"]["message_id"]
                goodbye = "Готово. Для занятия по рисованию возьми бумагу и карандаш."
                assert run(first, "orca", "--reply", mid, goodbye, "--end")["live"]
                assert wait_for(server, url, "received")["call"]["device"] == "desk"
            metrics = httpx2.get(url + "/api/quality", trust_env=False).json()["last_call"]
            print("Final SIP stats", metrics)
            assert metrics["sent"] > 0 and metrics["playout_underruns"] == 0
            assert metrics["reports"] and metrics["out_lost"] == 0
            messages = [json.loads(line) for line in log.read_text().splitlines()]
            assert (
                len(messages) == 2
                and messages[1][0] == messages[0][0]
                and messages[1][1].endswith("\n7")
            ), messages
            reply = heard("direct")
            assert "карандаш" in reply and "проверю" in reply and "не на связи" not in reply
            assert run(second, "orca", "--disconnect")["status"] == "disconnected"
            assert run(first, "orca", "--status")["number"] == "6"
            assert run(first, "orca", "--disconnect")["status"] == "disconnected"
            assert not wait_for(server, url)["lines"]
            print(
                "Restart, direct incoming SIP, voice, progress, MCP reply, second turn and release OK"
            )


if __name__ == "__main__":
    if not PHONE.exists():
        subprocess.run([ROOT / "sip/build.sh", "--test-phone"], check=True)
    with tempfile.TemporaryDirectory() as temp:
        exercise(Path(temp))
