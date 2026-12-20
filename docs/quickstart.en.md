# Call My Agent

Give each chat its own speed dial. An agent can ring the browser or a SIP handset, ask a question and receive your reply in the same MCP session. You can dial the chat back. Digits 1–9 can be reassigned without moving the chat's inbox to a different agent. The main interface, speech recognition and example scenarios are in Russian.

## Try a call

Use Docker Desktop with Linux containers or Docker Engine 25+ and a recent Compose plugin. Open a terminal at the root of the extracted source archive or clone the project first.

```sh
git clone https://github.com/Shteyd/call-my-agent.git
cd call-my-agent
docker compose -f compose.portable.yaml up -d --build --wait
```

The first run needs network access to build the image and download about 302 MiB of speech models. It runs on CPU. The echo test works without API credentials, an agent or a SIP phone.

The server also caches Onest and JetBrains Mono from `fonts.gstatic.com` (about 100 KiB) alongside the speech models. If the download fails, the UI uses system fonts. Text-only mode skips the download.

1. Open the [phone](http://127.0.0.1:8765/). Click **Включить звонок** if the browser asks you to enable audio.
2. Press **0**, click the red receiver and allow microphone access. Say “Привет” after the tone and pause. The phone repeats what it heard. Press **Esc** to hang up.
3. Click **Запустить тест** for an incoming call. The [admin panel](http://127.0.0.1:8765/admin) controls assignments and voices.

For text and keypad only, set `CMA_TEXT_ONLY=1` in a local `.env` next to `compose.yaml` before starting. Use `docker compose -f compose.portable.yaml stop` to stop the service. The two Docker volumes keep settings, messages and downloaded models across restarts. Avoid `down -v` if you need that data. The alternative `compose.yaml` shares host directories with an existing native Mac installation.

## Connect your chat

Add a Streamable HTTP MCP server at `http://127.0.0.1:8765/mcp` in your local client. Open [Линии](http://127.0.0.1:8765/#lines), create a line and paste the one-time pairing prompt into the intended chat. It expires after 15 minutes. Ask the agent to call you using `call_user` and retain its line key. While the client is listening via `receive_message`, it can respond immediately. Otherwise, the reply stays in the line's inbox. See the [MCP guide](mcp.md) for stdio and client examples.

## Native installation

With [uv](https://docs.astral.sh/uv/getting-started/installation/) installed, run `./cma` on macOS or Linux. Alternatively, from an activated Python 3.11 or 3.12 virtual environment, run `python -m pip install .` and then `cma serve`. Install `curl` for downloads. Use `cma doctor` for offline diagnostics and `cma doctor --download` to fetch missing base models or repair corrupt files. [SIP support](../sip/README.md) is tested on macOS. The [voice studio](voices.md) needs Apple Silicon and the MLX extra.

Keep the unauthenticated server bound to loopback. Stored messages and saved voices are in a local, unencrypted SQLite database. The MCP client may send text to its provider. Cloud questions and search via the optional dispatcher need your own provider credentials. See [data handling](guide.md#что-сохраняется) and the [MIT license](../LICENSE).
