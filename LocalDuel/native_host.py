"""Run the bundled native duel server in a separate, loopback-only process."""

import ctypes
import hashlib
import os
import socket
import struct
import sys
from pathlib import Path

SERVER_HASH = "171ebd0b8712d566a38a7e62341e7dfd4ee8dbf73f433ee053ec1228e46fa33d"
WINSOCK_IAT = 0x2A6548
WINSOCK_IMPORT_COUNT = 24
SERVER_MAIN = 0x147F0


def use_loopback(library):
    """Restrict this build's Winsock bind import in this child process."""
    winsock = ctypes.WinDLL("ws2_32")
    signature = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_int)
    bind = signature(("bind", winsock))
    original = ctypes.cast(bind, ctypes.c_void_p).value
    imports = (ctypes.c_void_p * WINSOCK_IMPORT_COUNT).from_address(library._handle + WINSOCK_IAT)
    matches = [index for index, address in enumerate(imports) if address == original]
    if len(matches) != 1:
        raise RuntimeError("无法确认原生服务器的 bind 接口。")

    @signature
    def bind_loopback(sock, address, length):
        if address and length == 16 and ctypes.c_ushort.from_address(address).value == socket.AF_INET:
            local = ctypes.create_string_buffer(ctypes.string_at(address, length), length)
            local[4:8] = socket.inet_aton("127.0.0.1")
            return bind(sock, local, length)
        winsock.WSASetLastError(10047)
        return -1

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    protect = kernel.VirtualProtect
    protect.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong))
    protect.restype = ctypes.c_int
    width = ctypes.sizeof(ctypes.c_void_p)
    slot = ctypes.addressof(imports) + matches[0] * width
    previous = ctypes.c_ulong()
    if not protect(slot, width, 4, ctypes.byref(previous)):
        raise ctypes.WinError(ctypes.get_last_error())
    ctypes.c_void_p.from_address(slot).value = ctypes.cast(bind_loopback, ctypes.c_void_p).value
    if not protect(slot, width, previous.value, ctypes.byref(previous)):
        raise ctypes.WinError(ctypes.get_last_error())
    return bind_loopback


def main():
    library_path, port, seed = sys.argv[1:]
    if struct.calcsize("P") != 8 or os.name != "nt":
        raise RuntimeError("本地决斗需要 64 位 Windows Python。")
    path = Path(library_path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != SERVER_HASH:
        raise RuntimeError("ygoserver.dll 与此版本的本地决斗扩展不匹配。")
    library = ctypes.CDLL(str(path))
    hook = use_loopback(library)
    # The exported string wrapper allocates only 13 argv slots, including argv[0].
    # Call the same server entry with space for its optional seed argument.
    entry = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p))
    start = entry(library._handle + SERVER_MAIN)
    args = f"ygoserver {int(port)} -1 5 0 F T F 8000 5 1 0 0 {seed}".encode("ascii").split()
    argv = (ctypes.c_char_p * (len(args) + 1))(*args, None)
    result = start(len(args), argv)
    del hook
    return result


if __name__ == "__main__":
    sys.exit(main())
