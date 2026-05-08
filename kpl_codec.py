#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🔐 kpl_codec.py — KPL TCP/SSL 二进制协议编解码
============================================================
KPL 的 TCP 协议是类 Protobuf 的自定义二进制格式:

  ┌────────┬────────────┬─────────────────────┐
  │ 1 byte │   2 bytes  │      payload        │
  │  type  │ length(LE) │  varint-encoded TLV │
  └────────┴────────────┴─────────────────────┘

  type:
    0x30 — 登录请求/响应
    0x40 — 市场情绪订阅/推送
    0x41 — 心跳
    0x50 — 板块强度推送
    其他 — 暂未实现

  payload:
    类似 Protocol Buffers 的 Varint TLV 嵌套结构
    field_tag = (field_number << 3) | wire_type
    wire_type: 0=Varint, 2=Length-delimited

本文件目的:
  - 提供安全的 Varint 编/解码
  - 提供包头封装与拆解
  - 提供 0x40 市场情绪包的解析器
  - 完全独立,可单元测试,不依赖任何业务模块
============================================================
"""
from __future__ import annotations

import struct
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("KPL_CODEC")
if not logger.handlers:
    logger.setLevel(logging.INFO)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s][KPL_CODEC] %(message)s"))
    logger.addHandler(_h)


# ════════════════════════════════════════════════════════════
#  常量
# ════════════════════════════════════════════════════════════

PKT_TYPE_LOGIN         = 0x30
PKT_TYPE_EMOTION       = 0x40
PKT_TYPE_HEARTBEAT     = 0x10
PKT_TYPE_HEARTBEAT_ACK = 0x11
PKT_TYPE_BLOCK         = 0x50

# 包头长度
HEADER_SIZE = 3   # 1 byte type + 2 bytes length(LE)

# 单包最大长度(防止恶意/异常包占满内存)
MAX_PACKET_BODY = 64 * 1024   # 64 KB

# Wire types (Protobuf 兼容)
WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_LENGTH_DELIM = 2
WIRE_FIXED32 = 5


# ════════════════════════════════════════════════════════════
#  Varint 编解码
# ════════════════════════════════════════════════════════════

def encode_varint(value: int) -> bytes:
    """编码无符号 varint。负数会按补码处理为大正整数(64-bit)。"""
    if value < 0:
        # 转成 64-bit 无符号
        value = value & ((1 << 64) - 1)
    out = bytearray()
    while True:
        if value < 0x80:
            out.append(value)
            return bytes(out)
        out.append((value & 0x7F) | 0x80)
        value >>= 7


def decode_varint(buf: bytes, offset: int = 0) -> Tuple[int, int]:
    """
    解码 varint,返回 (value, bytes_consumed)
    超过 10 字节抛异常(防御性)
    """
    value = 0
    shift = 0
    consumed = 0
    n = len(buf)
    while True:
        if offset + consumed >= n:
            raise ValueError(f"varint truncated at offset {offset + consumed}")
        if consumed >= 10:
            raise ValueError("varint too long (>10 bytes)")
        b = buf[offset + consumed]
        value |= (b & 0x7F) << shift
        consumed += 1
        if not (b & 0x80):
            break
        shift += 7
    return value, consumed


# ════════════════════════════════════════════════════════════
#  TLV 解析(Tag-Length-Value)
# ════════════════════════════════════════════════════════════

@dataclass
class TLVField:
    field_number: int
    wire_type: int
    value: Any   # int / bytes / List[TLVField](嵌套)


def parse_tlv_stream(buf: bytes, offset: int = 0, end: Optional[int] = None) -> List[TLVField]:
    """
    解析 TLV 流为字段列表。end 指定结束偏移(不含),默认到 buf 末尾。
    遇到无法识别的 wire_type 会跳过该字段(尽力而为)。
    """
    if end is None:
        end = len(buf)
    fields: List[TLVField] = []
    while offset < end:
        try:
            tag, n = decode_varint(buf, offset)
        except ValueError as e:
            logger.debug(f"TLV tag decode failed @{offset}: {e}")
            break
        offset += n
        wire_type = tag & 0x07
        field_num = tag >> 3

        if wire_type == WIRE_VARINT:
            try:
                v, n = decode_varint(buf, offset)
            except ValueError:
                break
            offset += n
            fields.append(TLVField(field_num, wire_type, v))

        elif wire_type == WIRE_LENGTH_DELIM:
            try:
                length, n = decode_varint(buf, offset)
            except ValueError:
                break
            offset += n
            if offset + length > end or length < 0 or length > MAX_PACKET_BODY:
                logger.debug(f"TLV length-delim invalid: len={length}")
                break
            payload = buf[offset:offset + length]
            offset += length
            fields.append(TLVField(field_num, wire_type, payload))

        elif wire_type == WIRE_FIXED64:
            if offset + 8 > end:
                break
            v = struct.unpack_from("<Q", buf, offset)[0]
            offset += 8
            fields.append(TLVField(field_num, wire_type, v))

        elif wire_type == WIRE_FIXED32:
            if offset + 4 > end:
                break
            v = struct.unpack_from("<I", buf, offset)[0]
            offset += 4
            fields.append(TLVField(field_num, wire_type, v))

        else:
            # 未知 wire_type → 终止解析以免错位
            logger.debug(f"unknown wire_type={wire_type} @field={field_num}")
            break

    return fields


# ════════════════════════════════════════════════════════════
#  数据包封装与拆包
# ════════════════════════════════════════════════════════════

def pack_packet(pkt_type: int, body: bytes) -> bytes:
    """组装一个完整的 KPL 数据包(含 3 字节包头)"""
    if not (0 <= pkt_type <= 0xFF):
        raise ValueError(f"pkt_type out of range: {pkt_type}")
    if len(body) > MAX_PACKET_BODY:
        raise ValueError(f"body too large: {len(body)} > {MAX_PACKET_BODY}")
    # KPL socket packets use big-endian length. The temp_kpl reference scripts
    # decode the 2-byte body length with struct.unpack(">H", ...).
    header = struct.pack(">BH", pkt_type, len(body))
    return header + body


def try_unpack_one(buf: bytearray) -> Optional[Tuple[int, bytes]]:
    """
    从环形缓冲区头部尝试拆出一个完整数据包。
    成功 → 返回 (pkt_type, body), 并就地从 buf 移除已消费字节
    数据不够 / 头部异常 → 返回 None
    """
    if len(buf) < HEADER_SIZE:
        return None
    pkt_type, body_len = struct.unpack_from(">BH", buf, 0)
    if body_len > MAX_PACKET_BODY:
        # 头部异常,可能是粘包/错位,丢弃 1 字节继续尝试
        logger.warning(f"abnormal body_len={body_len}, drop 1 byte to resync")
        del buf[0]
        return None
    if len(buf) < HEADER_SIZE + body_len:
        return None    # 数据不够,等下一次
    body = bytes(buf[HEADER_SIZE:HEADER_SIZE + body_len])
    del buf[:HEADER_SIZE + body_len]
    return pkt_type, body


# ════════════════════════════════════════════════════════════
#  预制包构造(登录 / 心跳 / 订阅情绪 / 订阅板块)
# ════════════════════════════════════════════════════════════

def build_login_packet(user_id: str, token: str, device_id: str, version: str) -> bytes:
    """
    构造登录请求(0x30)
    这里按 temp_kpl 中已验证可用的登录包结构来组织字段:
      - 固定前缀: 00 49 02 59 10 00 00
      - field 1: device_id
      - field 2: constant 1
      - field 3: version
      - field 4: constant 4
      - field 5: token
      - field 6: user_id
      - field 7: fallback token (协议该字段语义未完全反推,优先建议外部提供原始登录包)
      - field 8: constant 1
    """
    body = bytearray(bytes.fromhex("00 49 02 59 10 00 00"))

    def _put_string(field_num: int, val: str):
        tag = (field_num << 3) | WIRE_LENGTH_DELIM
        b = val.encode("utf-8")
        body.extend(encode_varint(tag))
        body.extend(encode_varint(len(b)))
        body.extend(b)

    def _put_int(field_num: int, val: int):
        tag = (field_num << 3) | WIRE_VARINT
        body.extend(encode_varint(tag))
        body.extend(encode_varint(val))

    _put_string(1, device_id)
    _put_int(2, 1)
    _put_string(3, version)
    _put_int(4, 4)
    _put_string(5, token)
    _put_string(6, user_id)
    _put_string(7, token)
    _put_int(8, 1)
    return pack_packet(PKT_TYPE_LOGIN, bytes(body))


def build_heartbeat_packet() -> bytes:
    """心跳包(0x41),body 为空"""
    return pack_packet(PKT_TYPE_HEARTBEAT, b"")


def build_subscribe_emotion_packet() -> bytes:
    """
    订阅市场情绪(0x40)
    用户提供的样本: 40 00 0A 00 2B 08 3E 00 00 03 02 08 3E
    去掉 3 字节头(40 00 0A) 后 body = 00 2B 08 3E 00 00 03 02 08 3E (10 bytes)
    我们直接复用该 body 模板,后续可用真实抓包替换。
    """
    body = bytes([0x00, 0x2B, 0x08, 0x3E, 0x00, 0x00, 0x03, 0x02, 0x08, 0x3E])
    return pack_packet(PKT_TYPE_EMOTION, body)


def build_subscribe_block_packet() -> bytes:
    """订阅板块流向(0x50),body 模板待实测,先给空 body"""
    return pack_packet(PKT_TYPE_BLOCK, b"")


# ════════════════════════════════════════════════════════════
#  0x40 市场情绪解析
# ════════════════════════════════════════════════════════════

@dataclass
class EmotionPacket:
    """解析后的市场情绪数据(尽力而为,缺字段为 None)"""
    raw_fields: List[TLVField] = field(default_factory=list)
    # 常见字段(按抓包推断,实际编号需校对)
    limit_up_count: Optional[int] = None        # 涨停家数
    limit_down_count: Optional[int] = None      # 跌停家数
    seal_rate: Optional[float] = None            # 封板率(%)
    break_rate: Optional[float] = None           # 破板率(%)
    up_count: Optional[int] = None               # 上涨家数
    down_count: Optional[int] = None             # 下跌家数
    sentiment_score: Optional[float] = None      # 情绪分(0~100)
    extras: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "limit_up_count": self.limit_up_count,
            "limit_down_count": self.limit_down_count,
            "seal_rate": self.seal_rate,
            "break_rate": self.break_rate,
            "up_count": self.up_count,
            "down_count": self.down_count,
            "sentiment_score": self.sentiment_score,
            "extras": self.extras,
        }


# 字段号 → 语义映射表(可被外部覆盖)
EMOTION_FIELD_MAP = {
    1: "limit_up_count",
    2: "limit_down_count",
    3: "up_count",
    4: "down_count",
    5: "seal_rate_x100",     # 通常服务端把百分比 *100 传整数
    6: "break_rate_x100",
    7: "sentiment_score_x100",
}


def parse_emotion_packet(body: bytes) -> EmotionPacket:
    """
    解析 0x40 情绪包 body 为 EmotionPacket
    所有字段都有失败容忍,缺什么字段就留 None
    """
    fields = parse_tlv_stream(body)
    pkt = EmotionPacket(raw_fields=fields)

    for f in fields:
        sem = EMOTION_FIELD_MAP.get(f.field_number)
        if sem is None:
            # 未识别字段 → 放到 extras
            pkt.extras[f"f{f.field_number}_w{f.wire_type}"] = (
                f.value if isinstance(f.value, (int, float, str)) else f"<bytes len={len(f.value)}>"
            )
            continue

        if sem.endswith("_x100"):
            # 百分比/分数字段
            base = sem[:-5]
            try:
                setattr(pkt, base, round(float(f.value) / 100.0, 2))
            except (TypeError, ValueError):
                pass
        else:
            try:
                setattr(pkt, sem, int(f.value))
            except (TypeError, ValueError):
                pass

    return pkt


# ════════════════════════════════════════════════════════════
#  自测
# ════════════════════════════════════════════════════════════

def _self_test():
    print("=" * 60)
    print("  KPL Codec 自测")
    print("=" * 60)

    # 1) varint 双向
    for v in [0, 1, 127, 128, 16384, 0xFFFFFF, 1 << 35]:
        enc = encode_varint(v)
        dec, n = decode_varint(enc)
        assert dec == v and n == len(enc), f"varint roundtrip failed for {v}"
    print("  ✅ varint 双向编码")

    # 2) pack/unpack
    body = b"hello kpl"
    pkt = pack_packet(PKT_TYPE_LOGIN, body)
    buf = bytearray(pkt)
    out = try_unpack_one(buf)
    assert out is not None and out[0] == PKT_TYPE_LOGIN and out[1] == body
    assert len(buf) == 0
    print("  ✅ pack/unpack")

    # 3) 粘包测试
    pkt2 = pack_packet(PKT_TYPE_HEARTBEAT, b"")
    buf = bytearray(pkt + pkt2 + pkt[:2])  # 1.5 包
    r1 = try_unpack_one(buf)
    r2 = try_unpack_one(buf)
    r3 = try_unpack_one(buf)
    assert r1 and r2 and r3 is None
    print(f"  ✅ 粘包: 拆出 {r1[0]:#x}, {r2[0]:#x}, 剩余 {len(buf)} 字节待续")

    # 4) 构造样本订阅情绪包
    sub = build_subscribe_emotion_packet()
    print(f"  ✅ 订阅情绪包 hex: {sub.hex()}")

    # 5) 模拟 0x40 解析
    # 构造一个带 limit_up_count=42 的 body
    fake_body = bytearray()
    for fn, val in [(1, 42), (2, 3), (3, 1820), (4, 2300),
                    (5, 7250), (6, 1500), (7, 6800)]:
        tag = (fn << 3) | WIRE_VARINT
        fake_body.extend(encode_varint(tag))
        fake_body.extend(encode_varint(val))
    pkt = parse_emotion_packet(bytes(fake_body))
    print(f"  ✅ 模拟解析: {pkt.to_dict()}")

    print("\n  全部自测通过。")


if __name__ == "__main__":
    _self_test()
