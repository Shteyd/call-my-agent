"""One phone shared across isolated HTTP and stdio MCP clients. No voice models needed."""

import asyncio
import os
import tempfile

import httpx2
from mcp import Client, StdioServerParameters
from smoke import HOST, ROOT, port, process

TOOLS = {
    "phone_status",
    "bind_line",
    "claim_line",
    "speak_progress",
    "call_user",
    "receive_message",
    "acknowledge_message",
}


async def exercise(number, folder, local=None):
    url = f"http://{HOST}:{number}"
    local = local or StdioServerParameters(
        command=str(ROOT / "cma"),
        args=["mcp", "--port", str(number)],
        env={"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "CMA_DATA_DIR": folder},
    )
    async with httpx2.AsyncClient(base_url=url, trust_env=False) as web:
        for _ in range(120):
            try:
                if (await web.get("/api/health")).status_code == 200:
                    break
            except httpx2.ConnectError:
                pass
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError("Server did not start")
        for i, transport in enumerate((url + "/mcp", local)):
            async with Client(transport, read_timeout_seconds=12) as client:
                assert {tool.name for tool in (await client.list_tools()).tools} == TOOLS

                async def invoke(name, **kw):
                    result = await client.call_tool(name, kw)
                    if result.is_error:
                        raise RuntimeError(result.content[0].text)
                    return result.structured_content

                async def post(endpoint, **data):
                    response = await web.post("/api/" + endpoint, json=data)
                    response.raise_for_status()
                    return response.json()

                async def wait_call(status, turn):
                    async with asyncio.timeout(5):
                        while True:
                            current = (await web.get("/api/state")).json().get("call") or {}
                            if current.get("status") == status and current.get("turn") == turn:
                                return current
                            await asyncio.sleep(0.03)

                assert not (await invoke("phone_status"))["busy"]
                reserved = await post("lines/create", number=str(i + 7), label="Тест")
                line = await invoke("claim_line", code=reserved["code"])
                assert line["number"] == str(i + 7)
                key = line["line_key"]
                other = (await invoke("bind_line", label="Другой чат", button=i + 1))["line_key"]
                call = asyncio.create_task(
                    invoke("call_user", line_key=key, question="Когда?", timeout_seconds=8)
                )
                current = await wait_call("ringing", 0)
                endpoint = "calls/" + current["id"] + "/"
                await post(endpoint + "pickup")
                await post(endpoint + "reply", reply="Завтра", method="text")
                msg = await call
                assert msg["reply"] == "Завтра" and msg["status"] == "answered"
                assert (await invoke("receive_message", line_key=other, wait_seconds=0))[
                    "status"
                ] == "empty"
                assert (await invoke("receive_message", line_key=key, wait_seconds=0))[
                    "message_id"
                ] == msg["message_id"]
                progress = {
                    "line_key": key,
                    "message_id": msg["message_id"],
                    "text": "Проверю расписание.",
                }
                assert (await invoke("speak_progress", **progress))["status"] == "accepted"
                assert (await invoke("speak_progress", **progress))["status"] == "already_sent"
                assert (await web.get("/api/state")).json()["call"]["progress"] == progress["text"]
                next_turn = asyncio.create_task(
                    invoke(
                        "acknowledge_message",
                        line_key=key,
                        message_id=msg["message_id"],
                        response="Во сколько?",
                        listen_seconds=5,
                    )
                )
                await wait_call("connected", 1)
                await post(endpoint + "shown", response_id=msg["message_id"])
                await post(endpoint + "reply", reply="В пять", method="text")
                msg = (await next_turn)["next"]
                assert msg["status"] == "pending" and msg["text"] == "В пять"
                assert not any(
                    item["waiting"] for item in (await invoke("phone_status"))["buttons"]
                )
                ack = await invoke(
                    "acknowledge_message",
                    line_key=key,
                    message_id=msg["message_id"],
                    response="Пока!",
                    end_call=True,
                )
                assert ack["live"]
                await wait_call("connected", 2)
                state = await post(endpoint + "shown", response_id=msg["message_id"])
                assert state["call"]["status"] == "received"
                print(["HTTP", "stdio"][i], "all seven tools OK")


if __name__ == "__main__":
    number = port()
    with (
        tempfile.TemporaryDirectory() as folder,
        process("./cma", "serve", "--text-only", "--port", str(number), data_dir=folder),
    ):
        asyncio.run(exercise(number, folder))
