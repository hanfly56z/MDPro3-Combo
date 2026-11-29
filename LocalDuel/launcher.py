"""Windows control panel for the MDPro3 offline duel."""

import asyncio
from concurrent.futures import CancelledError
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from match import BOT, BOT_DECKS, DATABASE, GAME, PORT, SERVER, Match


def prepare(directory):
    for file in (SERVER, BOT, DATABASE, GAME / "Data/script.zip"):
        if not file.is_file():
            raise FileNotFoundError(f"缺少文件 {file}")
    for name in ("Data/script.zip", "Data/lflist.conf", "Data/locales/zh-CN/cards.cdb"):
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(GAME / name, target)
    for name in ("cdb", "expansions", "specials", "script"):
        if (GAME / name).is_dir():
            shutil.copytree(GAME / name, directory / name)


class Launcher:
    def __init__(self, root):
        self.root = root
        self.messages = queue.SimpleQueue()
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever)
        self.thread.start()
        self.match = None
        self.temporary = None
        self.job = None
        self.closing = False

        root.title("MDPro3 本地人机")
        root.minsize(460, 0)
        frame = ttk.Frame(root, padding=20)
        frame.grid(sticky="nsew")
        root.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)

        self.deck = tk.StringVar(value="OldSchool")
        self.status = tk.StringVar(value="选择 AI 卡组，然后启动本地房间。")
        self.actions = tk.StringVar(value="可回退 0 步")
        ttk.Label(frame, text="AI 卡组").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.choices = ttk.Combobox(
            frame, state="readonly", values=tuple(BOT_DECKS), textvariable=self.deck
        )
        self.choices.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.start_button = ttk.Button(frame, text="启动新对局", command=self.start)
        self.start_button.grid(row=0, column=2, sticky="ew")
        self.undo_button = ttk.Button(frame, text="撤回上一步", command=self.undo, state="disabled")
        self.undo_button.grid(row=1, column=0, columnspan=2, sticky="ew", padx=(0, 8), pady=(12, 0))
        ttk.Button(frame, text="打开 MDPro3", command=self.open_game).grid(row=1, column=2, sticky="ew", pady=(12, 0))
        ttk.Button(frame, text="添加示例卡组", command=self.add_deck).grid(row=2, column=2, sticky="ew", pady=(10, 0))
        ttk.Label(frame, textvariable=self.actions).grid(row=2, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(frame, textvariable=self.status, wraplength=415).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(10, 0)
        )
        root.after(50, self.poll)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def set_status(self, text, count=0, busy=False):
        self.messages.put((text, count, busy))

    async def new_match(self, deck):
        await self.clear()
        self.set_status("正在启动本地对局…", busy=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="mdpro3-local-")
        directory = Path(self.temporary.name)
        await asyncio.to_thread(prepare, directory)
        self.match = Match(directory, deck, self.set_status)
        try:
            await self.match.start(PORT)
        except BaseException:
            await self.clear()
            raise

    async def clear(self):
        if self.match:
            await self.match.close()
            self.match = None
        if self.temporary:
            await asyncio.to_thread(self.temporary.cleanup)
            self.temporary = None

    def start(self):
        if self.job and not self.job.done():
            return
        if self.match and not messagebox.askyesno("启动新对局", "结束当前对局及其回退历史？"):
            return
        self.job = asyncio.run_coroutine_threadsafe(self.new_match(self.deck.get()), self.loop)

    def undo(self):
        if self.match and (not self.job or self.job.done()):
            self.job = asyncio.run_coroutine_threadsafe(self.match.rewind(), self.loop)

    def open_game(self):
        try:
            subprocess.Popen([str(GAME / "MDPro3.exe")], cwd=GAME)
        except OSError as error:
            messagebox.showerror("无法打开 MDPro3", str(error))

    def add_deck(self):
        source = GAME / "Data/Windbot/Decks/AI_OldSchool.ydk"
        target = GAME / "Deck/本地人机示例.ydk"
        try:
            data = source.read_bytes()
            target.parent.mkdir(exist_ok=True)
            with target.open("xb") as deck:
                deck.write(data)
        except FileExistsError:
            messagebox.showinfo("示例卡组", "卡组「本地人机示例」已在 Deck 文件夹中。")
        except OSError as error:
            messagebox.showerror("无法添加示例卡组", str(error))
        else:
            messagebox.showinfo("示例卡组", "已添加「本地人机示例」。请在 MDPro3 房间选择该卡组。")

    def poll(self):
        try:
            while True:
                text, count, busy = self.messages.get_nowait()
                self.status.set(text)
                self.actions.set(f"可回退 {count} 步")
                self.start_button.state(["disabled" if busy else "!disabled"])
                self.undo_button.state(["!disabled" if count and not busy else "disabled"])
        except queue.Empty:
            pass
        if self.job and self.job.done():
            try:
                self.job.result()
            except CancelledError:
                pass
            except Exception as error:
                self.set_status(str(error) or "启动本地对局超时。")
            self.job = None
        if not self.closing:
            self.root.after(50, self.poll)

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.root.withdraw()
        closing = asyncio.run_coroutine_threadsafe(self.shutdown(), self.loop)

        def finish():
            if not closing.done():
                self.root.after(50, finish)
                return
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join()
            self.loop.close()
            self.root.destroy()

        finish()

    async def shutdown(self):
        # Let any in-progress restore finish so its temporary processes are also cleaned up.
        if self.job:
            await asyncio.gather(asyncio.wrap_future(self.job), return_exceptions=True)
        await self.clear()


if __name__ == "__main__":
    root = tk.Tk()
    Launcher(root)
    root.mainloop()
