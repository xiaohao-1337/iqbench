"""Read and set RKAIQ gray mode."""

import socket
import struct

from rkaiq_controls import GRAY_CPSL, GRAY_OFF, GRAY_ON


HEADER = struct.Struct("<2sIiiI")
U32 = struct.Struct("<I")
GRAY_SET = 0x1250
GRAY_GET = 0x1251


def payload_hash(payload):
    # Gray mode requests and replies carry either zero bytes or one 32-bit value.
    factor = 0x5BD1E995
    mask = 0xFFFFFFFF
    value = 97 ^ len(payload)
    if payload:
        word = (U32.unpack(payload)[0] * factor) & mask
        word = ((word ^ (word >> 24)) * factor) & mask
        value = ((value * factor) & mask) ^ word
    value = ((value ^ (value >> 13)) * factor) & mask
    return value ^ (value >> 15)


def read_exact(connection, count):
    data = bytearray()
    while len(data) < count:
        chunk = connection.recv(count - len(data))
        if not chunk:
            raise ConnectionError("RKAIQ closed the socket before sending a complete reply")
        data.extend(chunk)
    return data


def request(path, command, payload=b""):
    size = HEADER.size + len(payload) + U32.size
    packet = HEADER.pack(b"RK", size, command, 0, len(payload))
    packet += payload + U32.pack(payload_hash(payload))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        connection.connect(path)
        connection.sendall(packet)
        magic, size, reply_command, result, length = HEADER.unpack(
            read_exact(connection, HEADER.size)
        )
        if (
            magic != b"RK"
            or reply_command != command
            or length not in (0, U32.size)
            or size != HEADER.size + length + U32.size
        ):
            raise OSError("Invalid RKAIQ reply header")
        reply = read_exact(connection, length)
        (checksum,) = U32.unpack(read_exact(connection, U32.size))
        if reply and checksum != payload_hash(reply):
            raise OSError("RKAIQ reply checksum mismatch")
        if result != 0:
            raise OSError(f"RKAIQ command 0x{command:04x} returned {result}")
        return reply


def gray_mode(path):
    reply = request(path, GRAY_GET)
    if len(reply) != U32.size:
        raise OSError("RKAIQ did not return a gray mode value")
    (value,) = U32.unpack(reply)
    if value not in (GRAY_CPSL, GRAY_OFF, GRAY_ON):
        raise OSError(f"RKAIQ returned an unknown gray mode value: {value}")
    return value
