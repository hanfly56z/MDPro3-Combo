"""Local Unity plug-in's player connection and stdin/stdout transport."""

import asyncio
import base64
from pathlib import Path
import sqlite3
import struct
import sys
import tempfile
import threading

from launcher import prepare
from match import (
    BOT_DECKS, DATABASE, GAME, FIRST, GAME_MESSAGE, HAND, JOIN, LOOPBACK, PLAYER_INFO, READY, RESPONSE,
    START, TIMEOUT, UPDATE_DECK, Match, is_prompt, receive, send,
)


def emit(kind, value=""):
    print(f"{kind} {value}", flush=True)


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def pack_frames(packets):
    return b"".join(struct.pack("<H", len(packet) - 1) + packet[1:] for packet in packets)


def status(message, count, busy):
    emit("STATUS", f"{count} {int(busy)} {encoded(message.encode('utf-8'))}")


def fixed_name(value):
    return value.encode("utf-16le")[:38].ljust(40, b"\x00")


def load_deck(file_name):
    root = (GAME / "Deck").resolve()
    path = (root / file_name).resolve()
    if path.parent != root or path.suffix.lower() != ".ydk":
        raise ValueError("请选择 Deck 文件夹中的 YDK 卡组。")
    sections = {"#main": [], "#extra": [], "!side": []}
    section = "#main"
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        value = line.strip().lower()
        if value in sections:
            section = value
        elif value.isascii() and value.isdecimal():
            code = int(value)
            if 0 < code < 1 << 32:
                sections[section].append(code)
    main, extra, side = sections.values()
    if len(main) < 5:
        raise ValueError("卡组需要至少 5 张主卡组卡片。")
    return struct.pack(f"<{len(main) + len(extra) + len(side) + 2}I", len(main) + len(extra), len(side),
                       *main, *extra, *side)


def describe(prompt, response):
    msg = prompt[1]
    action = int.from_bytes(response[:4], "little")
    if msg == 11:
        return {
            0: "通常召唤", 1: "特殊召唤", 2: "改变表示形式", 3: "盖放怪兽",
            4: "盖放魔法／陷阱", 5: "发动卡片或效果", 6: "进入战斗阶段", 7: "结束回合",
            8: "洗切手牌",
        }.get(action & 0xffff, "主阶段操作")
    if msg == 10:
        return {0: "发动战斗阶段效果", 1: "宣言攻击", 2: "进入主要阶段 2", 3: "结束回合"}.get(
            action & 0xffff, "战斗阶段操作"
        )
    if msg == 16:
        return "连锁发动效果"
    if msg in (12, 13):
        return "确认选择" if action else "拒绝选择"
    if msg in (18, 24):
        return "选择区域"
    if msg == 19:
        return "选择表示形式"
    return "选择卡片或选项"


def selected_code(prompt, response):
    if len(response) != 4:
        return 0
    action, index = struct.unpack("<HH", response)
    if prompt[1] == 11:
        widths = (7, 7, 7, 7, 7, 11)
    elif prompt[1] == 10:
        widths = (11, 8)
    else:
        return 0
    if action >= len(widths):
        return 0
    offset = 3
    for group, width in enumerate(widths[:action + 1]):
        if offset >= len(prompt) or offset + 1 + prompt[offset] * width > len(prompt):
            return 0
        if group == action and index < prompt[offset]:
            return struct.unpack_from("<I", prompt, offset + 1 + index * width)[0] & 0x7fffffff
        offset += 1 + prompt[offset] * width
    return 0


def step_label(match, response, cards):
    prompt = match.pending
    turn = sum(packet[:2] == b"\x01\x28" for packet in match.backend.frames[0])
    label = f"第 {turn} 回合 · {describe(prompt, response)}"
    code = selected_code(prompt, response)
    if code:
        result = cards.execute("SELECT name FROM texts WHERE id = ?", (code,)).fetchone()
        if result and result[0]:
            label += f"「{result[0]}」"
    return label


async def feed_game(reader, writer, deck, first, version, match):
    send(writer, bytes((PLAYER_INFO,)) + fixed_name("玩家"))
    send(writer, bytes((JOIN,)) + struct.pack("<HHI", version, 0xcccc, 0) + fixed_name(""))
    started = False
    in_duel = False
    while True:
        if in_duel:
            packet = await receive(reader)
        else:
            packet = await asyncio.wait_for(receive(reader), TIMEOUT * 2)
        opcode = packet[0]
        if opcode == 0x13 and packet[1:] == b"\x10":
            send(writer, bytes((UPDATE_DECK,)) + deck)
            send(writer, bytes((READY,)))
        elif opcode == 0x21 and packet[1:] == b"\x19" and not started:
            started = True
            send(writer, bytes((START,)))
        elif opcode == 3:
            send(writer, bytes((HAND, 2)))
        elif opcode == 4:
            send(writer, bytes((FIRST, int(first))))
        elif opcode == 2:
            raise RuntimeError("原生服务器拒绝了卡组或对局请求。")
        elif opcode == GAME_MESSAGE:
            in_duel = True
            emit("FRAME", encoded(packet[1:]))


async def command_loop(commands, match, cards):
    while True:
        command = await commands.get()
        if command is None or command == "EXIT":
            return
        action, _, value = command.partition(" ")
        if action == "RESP":
            if not match.pending or not is_prompt(match.pending):
                continue
            response = base64.b64decode(value, validate=True)
            label = step_label(match, response, cards)
            old = len(match.history)
            # Operate on the same event loop so every label belongs to its exact input.
            match.submit(0, bytes((RESPONSE,)) + response)
            if len(match.history) > old and match.history[-1].checkpoint:
                emit("STEP", encoded(label.encode("utf-8")))
        elif action == "UNDO":
            checkpoint = int(value) if value else None
            def restore(packets, field):
                history = pack_frames(packets)
                turn, visual = field
                emit("RESTORE_FIELD", f"{turn} {encoded(pack_frames(visual))} {encoded(history)}")
            await match.rewind(checkpoint, restore)


async def run(deck_file, bot, first, version):
    loop = asyncio.get_running_loop()
    commands = asyncio.Queue()

    def read_commands():
        for line in sys.stdin:
            loop.call_soon_threadsafe(commands.put_nowait, line.strip())
        if not loop.is_closed():
            loop.call_soon_threadsafe(commands.put_nowait, None)

    threading.Thread(target=read_commands, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="mdpro3-combo-") as folder:
        path = Path(folder)
        deck = load_deck(deck_file)
        await asyncio.to_thread(prepare, path)
        match = Match(path, bot, status, bot_hand=1, prepare_rewind=True)
        writer = None
        tasks = []
        try:
            await match.start(0)
            reader, writer = await asyncio.open_connection(LOOPBACK, match.port)
            cards = sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)
            try:
                tasks = [asyncio.create_task(feed_game(reader, writer, deck, first, version, match)),
                         asyncio.create_task(command_loop(commands, match, cards))]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                cards.close()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if writer:
                writer.close()
            await match.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        deck_file, bot, first, version = sys.argv[1:]
        if bot not in BOT_DECKS:
            raise ValueError("请选择受支持的 AI 卡组。")
        asyncio.run(run(deck_file, bot, first == "1", int(version)))
    except (ValueError, OSError, EOFError, RuntimeError, TimeoutError) as error:
        emit("ERROR", encoded((str(error) or "本地对局等待超时。").encode("utf-8")))
        sys.exit(1)
