"""One localhost duel and its in-memory input/response history."""

import asyncio
import base64
from dataclasses import dataclass
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
GAME = Path(os.environ.get("MDPRO3_COMBO_GAME_ROOT", str(HERE.parent))).resolve()
BOT = GAME.parent / "YGOPro2" / "WindBot" / "WindBot.Combo.exe"
BOT_DECKS = {"OldSchool": "OldSchool", "BlueEyes": "Blue-Eyes", "DarkMagician": "DarkMagician"}
SERVER = GAME / "MDPro3_Data/Plugins/x86_64/ygoserver.dll"
DATABASE = GAME / "Data/locales/zh-CN/cards.cdb"
LOOPBACK = "127.0.0.1"
PORT = 7911

RESPONSE, UPDATE_DECK, HAND, FIRST, PLAYER_INFO, JOIN = 1, 2, 3, 4, 0x10, 0x12
LEAVE, SURRENDER, READY, NOT_READY, START = 0x13, 0x14, 0x22, 0x23, 0x25
INPUTS = {RESPONSE, UPDATE_DECK, HAND, FIRST, PLAYER_INFO, JOIN, SURRENDER, READY, NOT_READY, START}
GAME_MESSAGE, DUEL_START, DUEL_END = 1, 0x15, 0x16
SERVER_HISTORY = {GAME_MESSAGE, 2, 3, 4, 5, 6, 9, 0x12, 0x13, DUEL_START, DUEL_END, 0x20, 0x21, 0x22}
ROOM_HISTORY = {9, 0x12, 0x13, DUEL_START, 0x20, 0x21, 0x22}
CORE_RETRY, CORE_WAITING, CORE_START, CORE_WIN, CORE_CHAIN = 1, 3, 4, 5, 16
PROMPTS = set(range(10, 17)) | {18, 19, 20, 21, 22, 23, 24, 25, 26, 132, 140, 141, 142, 143, 144}
TIMEOUT = 5
REQUEST_FIELD = 0x30
CORE_HINT, CORE_UPDATE_DATA, CORE_UNSELECT, CORE_TURN, CORE_PHASE, CORE_RELOAD = 2, 6, 26, 40, 41, 162


async def receive(reader):
    size, = struct.unpack("<H", await reader.readexactly(2))
    if not size:
        raise ValueError("收到了空的决斗数据包。")
    return await reader.readexactly(size)


def send(writer, packet):
    writer.write(struct.pack("<H", len(packet)) + packet)


def is_prompt(packet):
    return packet[0] == GAME_MESSAGE and len(packet) >= 2 and packet[1] in PROMPTS


def game_event(packet, message):
    return packet[:2] == bytes((GAME_MESSAGE, message))


def available_port():
    with socket.socket() as listener:
        listener.bind((LOOPBACK, 0))
        return listener.getsockname()[1]


async def stop_process(process):
    if process and process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


def log_tail(path):
    if path.is_file():
        return path.read_bytes()[-1200:].decode("utf-8", errors="replace").strip()
    return ""


@dataclass(frozen=True)
class Input:
    seat: int
    packet: bytes
    seen: tuple[int, int]
    checkpoint: bool


@dataclass
class Prepared:
    backend: "Backend"
    bot: "Bot"
    index: int = 0
    target: Input | None = None
    seen: tuple[int, int] = (0, 0)
    bot_seen: int = 0

    async def close(self):
        await self.backend.close()
        await self.bot.close()


class Backend:
    def __init__(self, directory, seed, number):
        self.directory = directory
        self.seed = seed
        self.log = directory / f"server-{number}.log"
        self.process = None
        self.writers = []
        self.readers = []
        self.frames = [[], []]
        self.changed = asyncio.Event()
        self.disconnected = False
        self.deliver = None
        self.field = None
        self.field_done = asyncio.Event()

    async def start(self):
        port = available_port()
        with self.log.open("wb") as log:
            self.process = await asyncio.create_subprocess_exec(
                sys.executable, str(HERE / "native_host.py"), str(SERVER), str(port), self.seed,
                cwd=self.directory, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        async with asyncio.timeout(TIMEOUT):
            for seat in range(2):
                while not self.disconnected:
                    if self.process.returncode is not None:
                        raise RuntimeError(f"原生决斗服务器启动失败。{log_tail(self.log)}")
                    try:
                        reader, writer = await asyncio.open_connection(LOOPBACK, port)
                    except OSError:
                        await asyncio.sleep(0.05)
                        continue
                    self.writers.append(writer)
                    self.readers.append(asyncio.create_task(self.collect(seat, reader)))
                    break
        if len(self.writers) != 2:
            raise RuntimeError("原生决斗服务器未能开放双方座位。")

    async def collect(self, seat, reader):
        try:
            while True:
                packet = await receive(reader)
                if seat == 0 and self.field is not None:
                    if packet == bytes((REQUEST_FIELD,)):
                        self.field_done.set()
                    else:
                        self.field.append(packet)
                    continue
                if packet[0] in SERVER_HISTORY:
                    self.frames[seat].append(packet)
                    self.changed.set()
                if self.deliver:
                    self.deliver(seat, packet)
        except (OSError, EOFError, ValueError):
            self.disconnected = True
            self.changed.set()
            self.field_done.set()

    def counts(self):
        return tuple(map(len, self.frames))

    def submit(self, seat, packet):
        send(self.writers[seat], packet)

    async def read_field(self):
        self.field = []
        self.field_done.clear()
        try:
            self.submit(0, bytes((REQUEST_FIELD,)))
            await asyncio.wait_for(self.field_done.wait(), TIMEOUT)
            if self.disconnected:
                raise RuntimeError("场面读取时原生服务器断开。")
            return tuple(self.field)
        finally:
            self.field = None

    async def verify(self, original, counts, verified):
        """Compare each seat's transcript independently of TCP arrival order."""
        async with asyncio.timeout(TIMEOUT):
            while any(len(stream) < count for stream, count in zip(self.frames, counts)):
                if self.disconnected:
                    raise RuntimeError("回退时原生服务器提前断开。")
                self.changed.clear()
                await self.changed.wait()
        for seat, count in enumerate(counts):
            start = verified[seat]
            if self.frames[seat][start:count] != original[seat][start:count]:
                raise RuntimeError("同一种子下产生了不同的决斗消息，本次回退已取消。")
        return counts

    async def close(self):
        self.deliver = None
        for task in self.readers:
            task.cancel()
        await asyncio.gather(*self.readers, return_exceptions=True)
        for writer in self.writers:
            writer.close()
        await stop_process(self.process)


class Bot:
    def __init__(self, directory, deck, seed, number, hand):
        self.log = directory / f"windbot-{number}.log"
        self.deck = BOT_DECKS[deck]
        self.seed = seed
        self.hand = hand
        self.process = None
        self.reader = None
        self.writer = None
        self.task = None
        self.listener = None

    async def start(self):
        connection = asyncio.get_running_loop().create_future()

        def accept(reader, writer):
            if connection.done():
                writer.close()
            else:
                connection.set_result((reader, writer))

        self.listener = await asyncio.start_server(accept, LOOPBACK, 0, family=socket.AF_INET)
        try:
            port = self.listener.sockets[0].getsockname()[1]
            with self.log.open("wb") as log:
                self.process = await asyncio.create_subprocess_exec(
                    str(BOT), "Name=WindBot", f"Deck={self.deck}", f"Host={LOOPBACK}",
                    f"Port={port}", f"DbPath={DATABASE}", f"ComboSeed={self.seed}", "Chat=False",
                    f"Hand={self.hand}",
                    cwd=BOT.parent,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            try:
                self.reader, self.writer = await asyncio.wait_for(connection, TIMEOUT)
            except TimeoutError as error:
                raise RuntimeError(f"WindBot 未能连接。{log_tail(self.log)}") from error
        finally:
            self.listener.close()

    async def expect(self, packet):
        async with asyncio.timeout(TIMEOUT):
            while True:
                actual = await receive(self.reader)
                if actual[0] in INPUTS:
                    break
        if packet[0] != actual[0]:
            raise RuntimeError("WindBot 发出的操作顺序不同，本次回退已取消。")
        if packet[0] in {RESPONSE, UPDATE_DECK} and packet != actual:
            raise RuntimeError("WindBot 重放时选择了不同操作，本次回退已取消。")

    def deliver(self, packet):
        if self.writer and not self.writer.is_closing():
            send(self.writer, packet)

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.writer:
            self.writer.close()
        await stop_process(self.process)
        if self.listener:
            await self.listener.wait_closed()


class Match:
    def __init__(self, directory, deck, notify, *, bot_hand=0, prepare_rewind=False):
        self.directory = directory
        self.deck = deck
        self.notify = notify
        self.duel_seed = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        self.bot_seed = secrets.randbits(31)
        self.bot_hand = bot_hand
        self.sequence = 0
        self.listener = None
        self.backend = None
        self.bot = None
        self.player = None
        self.player_task = None
        self.bot_start_task = None
        self.history = []
        self.pending = None
        self.last_prompt = None
        self.started = False
        self.ended = False
        self.restoring = False
        self.resume = False
        self.deferred = []
        self.port = None
        self.prepare_rewind = prepare_rewind
        self.prepared = []
        self.preparing = None
        self.preparing_index = -1
        self.closing = False

    def status(self, message):
        self.notify(message, sum(entry.checkpoint for entry in self.history), self.restoring)

    async def start(self, port=PORT):
        self.backend = Backend(self.directory, self.duel_seed, 0)
        await self.backend.start()
        self.backend.deliver = self.deliver
        self.listener = await asyncio.start_server(self.connect_player, LOOPBACK, port, family=socket.AF_INET)
        self.port = self.listener.sockets[0].getsockname()[1]
        self.status(f"在 MDPro3 的「传统联机」加入 {LOOPBACK}:{self.port}，密码留空。")

    async def start_bot(self):
        bot = Bot(self.directory, self.deck, self.bot_seed, 0, self.bot_hand)
        try:
            await bot.start()
            self.bot = bot
            bot.task = asyncio.create_task(self.listen_bot(bot))
        except asyncio.CancelledError:
            await bot.close()
            raise
        except (OSError, RuntimeError) as error:
            self.status(str(error))
            await bot.close()

    def deliver(self, seat, packet):
        if seat == 1:
            if self.bot:
                self.bot.deliver(packet)
            return
        if game_event(packet, CORE_START):
            self.started = True
            self.status("对局进行中。")
        elif game_event(packet, CORE_WIN) or packet[0] == DUEL_END:
            self.ended = True
            self.status("对局已结束。仍可回退本局的玩家操作。")
        if is_prompt(packet):
            self.pending = self.last_prompt = packet
        elif game_event(packet, CORE_RETRY):
            self.pending = self.last_prompt
            for index in reversed(range(len(self.history))):
                entry = self.history[index]
                if entry.seat == 0 and entry.packet[0] == RESPONSE:
                    if entry.checkpoint:
                        self.history[index] = Input(entry.seat, entry.packet, entry.seen, False)
                        self.status("刚才的操作被规则引擎拒绝，请重新选择。")
                    break
        if self.player and not self.player.is_closing() and not self.resume:
            send(self.player, packet)

    def submit(self, seat, packet):
        if packet[0] not in INPUTS:
            return
        if self.resume and seat == 0:
            return
        if self.restoring:
            self.deferred.append((seat, packet))
            return
        checkpoint = False
        if seat == 0 and packet[0] == RESPONSE:
            if not self.started or not self.pending or self.ended:
                return
            no_chain = game_event(self.pending, CORE_CHAIN) and packet[1:] == b"\xff\xff\xff\xff"
            checkpoint = not no_chain
            self.pending = None
        self.history.append(Input(seat, packet, self.backend.counts(), checkpoint))
        self.backend.submit(seat, packet)
        if checkpoint:
            self.status("对局进行中。")
            if self.prepare_rewind:
                self.schedule_prepare()

    async def listen_bot(self, bot):
        try:
            while bot is self.bot:
                packet = await receive(bot.reader)
                if bot is self.bot:
                    self.submit(1, packet)
        except (EOFError, OSError, ValueError):
            if bot is self.bot and not self.ended:
                self.status(f"WindBot 已断开。{log_tail(bot.log)}")

    def reconnect_packets(self):
        for packet in self.restore_packets(self.backend.frames[0], room=True):
            yield packet

    @staticmethod
    def restore_packets(stream, *, room=False, keep_prompts=False):
        latest = max(index for index, packet in enumerate(stream) if is_prompt(packet))
        for index, packet in enumerate(stream):
            if packet[0] in ROOM_HISTORY:
                if room:
                    yield packet
            elif packet[0] == GAME_MESSAGE:
                if not keep_prompts and is_prompt(packet) and index != latest:
                    continue
                if game_event(packet, CORE_WAITING) or game_event(packet, CORE_RETRY):
                    continue
                yield packet

    @staticmethod
    async def restore_field(backend, stream, prompt):
        turn = sum(game_event(packet, CORE_TURN) for packet in stream)
        snapshot = await backend.read_field()
        phase = next((packet for packet in snapshot if game_event(packet, CORE_PHASE)), None)
        reload = next((packet for packet in snapshot if game_event(packet, CORE_RELOAD)), None)
        zones = tuple(packet for packet in snapshot if game_event(packet, CORE_UPDATE_DATA))
        if phase is None or len(phase) != 4 or not reload:
            raise ValueError("原生规则引擎没有返回完整的回退场面。")
        # Each side has seven monster slots, eight spell slots and six pile counts.
        cursor = 3
        try:
            for _ in range(2):
                cursor += 4
                for count, occupied_bytes in ((7, 2), (8, 1)):
                    for _ in range(count):
                        cursor += 1 + (occupied_bytes if reload[cursor] else 0)
                cursor += 6
            chain_count = reload[cursor]
        except IndexError as error:
            raise ValueError("原生回退场面缺少卡片区或连锁数据。") from error
        if len(reload) != cursor + 1 + chain_count * 15:
            raise ValueError("原生回退场面的连锁数据长度不匹配。")
        expected = {(player, location) for player in (0, 1) for location in (2, 4, 8, 16, 32, 64)}
        if len(zones) != len(expected) or {tuple(packet[2:4]) for packet in zones} != expected:
            raise ValueError("原生回退场面缺少卡片区数据。")
        hints = {}
        passed_prompt = False
        last = next(i for i in range(len(stream) - 1, -1, -1) if stream[i] == prompt)
        for packet in reversed(stream[:last]):
            if game_event(packet, CORE_PHASE) or game_event(packet, CORE_TURN):
                break
            if is_prompt(packet):
                passed_prompt = True
            if game_event(packet, CORE_HINT) and len(packet) > 2:
                kind = packet[2]
                if kind == 1 or (kind == 3 and (not passed_prompt or game_event(prompt, CORE_UNSELECT))):
                    hints.setdefault(kind, packet)
            if len(hints) == 2:
                break
        return turn, (reload, *zones, phase, *reversed(tuple(hints.values())), prompt)

    async def connect_player(self, reader, writer):
        if (self.player and not self.player.is_closing()) or self.restoring:
            writer.close()
            return
        if self.history and not self.resume:
            writer.close()
            return
        self.player = writer
        self.player_task = asyncio.current_task()
        try:
            while True:
                packet = await receive(reader)
                if packet[0] == LEAVE:
                    break
                if self.resume:
                    if packet[0] == JOIN:
                        packets = list(self.reconnect_packets())
                        start = next(i for i, out in enumerate(packets) if out[0] == DUEL_START)
                        for out in packets[:start]:
                            send(writer, out)
                        await writer.drain()
                        # MDPro3 opens the room and its chat panel asynchronously on JOIN.
                        await asyncio.sleep(0.5)
                        for out in packets[start:]:
                            send(writer, out)
                        await writer.drain()
                        self.resume = False
                        self.status("已恢复到上一步操作前，可继续决斗。")
                    continue
                self.submit(0, packet)
                if packet[0] == JOIN and self.bot_start_task is None:
                    self.bot_start_task = asyncio.create_task(self.start_bot())
        except (EOFError, OSError, ValueError):
            pass
        finally:
            if self.player is writer:
                self.player = None
                self.player_task = None
                if self.resume:
                    self.status(f"请退出旧对局，再直连 {LOOPBACK}:{self.port} 继续。")
                elif not self.ended:
                    self.status("MDPro3 已断开。可回退后重连，或开始新对局。")
            writer.close()

    def valid_prepared(self, saved):
        return (saved.index < len(self.history) and self.history[saved.index] is saved.target
                and not saved.backend.disconnected and saved.bot.process.returncode is None)

    def schedule_prepare(self):
        if self.restoring or self.closing or self.preparing is not None:
            return
        index = next((i for i in reversed(range(len(self.history))) if self.history[i].checkpoint), -1)
        if index < 0 or any(item.index == index and self.valid_prepared(item) for item in self.prepared):
            return
        self.preparing_index = index
        self.preparing = asyncio.create_task(self.warm_checkpoint(index))

    async def warm_checkpoint(self, index):
        target = self.history[index]
        saved = None
        succeeded = False
        try:
            for item in self.prepared[:]:
                if not self.valid_prepared(item):
                    self.prepared.remove(item)
                    await item.close()
            if len(self.prepared) >= 2:
                saved = self.prepared.pop(0)
            saved = await self.prepare_checkpoint(index, saved)
            if self.valid_prepared(saved):
                self.prepared.append(saved)
                self.prepared.sort(key=lambda item: item.index)
                succeeded, saved = True, None
        except (OSError, EOFError, RuntimeError, TimeoutError, ValueError):
            pass
        finally:
            if saved:
                await saved.close()
            self.preparing = None
            self.preparing_index = -1
            if succeeded and index < len(self.history) and self.history[index] is target and any(
                entry.checkpoint for entry in self.history[index + 1:]
            ):
                self.schedule_prepare()

    async def prepare_checkpoint(self, index, saved=None):
        target = self.history[index]
        inputs = self.history[:index]
        original = self.backend.frames
        new = saved is None
        if new:
            self.sequence += 1
            saved = Prepared(
                Backend(self.directory, self.duel_seed, self.sequence),
                Bot(self.directory, self.deck, self.bot_seed, self.sequence, self.bot_hand),
            )
        backend, bot = saved.backend, saved.bot
        started = False
        try:
            if new:
                await backend.start()
                await bot.start()
            for entry in inputs[saved.index:]:
                saved.seen = await backend.verify(original, entry.seen, saved.seen)
                if entry.seat == 1:
                    for packet in backend.frames[1][saved.bot_seen:entry.seen[1]]:
                        bot.deliver(packet)
                    saved.bot_seen = entry.seen[1]
                    await bot.expect(entry.packet)
                backend.submit(entry.seat, entry.packet)
            saved.seen = await backend.verify(original, target.seen, saved.seen)
            saved.index, saved.target = index, target
            started = True
            return saved
        finally:
            if new and not started:
                await saved.close()

    async def rewind(self, checkpoint=None, restore=None):
        if self.restoring:
            return False
        points = [i for i, entry in enumerate(self.history) if entry.checkpoint]
        if checkpoint is None:
            checkpoint = len(points) - 1
        index = points[checkpoint] if 0 <= checkpoint < len(points) else None
        if index is None:
            return False
        target = self.history[index]
        self.restoring = True
        self.status("正在还原双方的决斗状态…")
        saved = None
        committed = False
        try:
            if self.preparing:
                task = self.preparing
                if self.preparing_index > index:
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if self.preparing is task:
                    self.preparing = None
                    self.preparing_index = -1
            candidates = [item for item in self.prepared if item.index <= index and self.valid_prepared(item)]
            if candidates:
                saved = candidates[-1]
                self.prepared.remove(saved)
            saved = await self.prepare_checkpoint(index, saved)
            backend, bot = saved.backend, saved.bot
            stream = backend.frames[0][:target.seen[0]]
            prompt = next((p for p in reversed(stream) if is_prompt(p)), None)
            if prompt is None:
                raise RuntimeError("这个回退点缺少玩家操作提示。")
            if restore:
                field = await self.restore_field(backend, stream, prompt)
                restore(tuple(self.restore_packets(stream, keep_prompts=True)), field)
            old_backend, old_bot = self.backend, self.bot
            old_backend.deliver = None
            for packet in backend.frames[1][saved.bot_seen:]:
                bot.deliver(packet)
            self.backend, self.bot = backend, bot
            self.backend.deliver = self.deliver
            self.history = self.history[:index]
            self.pending = self.last_prompt = prompt
            self.ended, self.resume = False, restore is None
            if self.resume and self.player:
                self.player.close()
                self.player = None
            committed = True
            self.deferred.clear()
            self.restoring = False
            self.bot.task = asyncio.create_task(self.listen_bot(self.bot))
            await old_backend.close()
            if old_bot:
                await old_bot.close()
            for item in self.prepared[:]:
                if item.index >= index:
                    self.prepared.remove(item)
                    await item.close()
        except (OSError, EOFError, RuntimeError, TimeoutError, ValueError) as error:
            reason = str(error) or "还原等待超时"
            self.notify(f"回退失败，原对局仍可继续。{reason}", sum(e.checkpoint for e in self.history), False)
        finally:
            self.restoring = False
            deferred, self.deferred = self.deferred, []
            if not committed:
                for seat, packet in deferred:
                    self.submit(seat, packet)
                if saved:
                    await saved.close()
        if committed:
            self.status("已回退，请重新选择。" if restore else "已回退。退出旧对局，再点「加入游戏」即可继续。")
        return committed

    async def close(self):
        self.closing = True
        if self.preparing:
            self.preparing.cancel()
            await asyncio.gather(self.preparing, return_exceptions=True)
        for item in self.prepared:
            await item.close()
        if self.listener:
            self.listener.close()
        if self.player:
            self.player.close()
        if self.player_task:
            self.player_task.cancel()
            await asyncio.gather(self.player_task, return_exceptions=True)
        if self.bot_start_task:
            self.bot_start_task.cancel()
            await asyncio.gather(self.bot_start_task, return_exceptions=True)
        if self.bot:
            await self.bot.close()
        if self.backend:
            await self.backend.close()
        if self.listener:
            await self.listener.wait_closed()
