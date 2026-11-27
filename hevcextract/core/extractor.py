"""流式提取：mdat 内 length-prefixed / AnnexB HEVC(NAL) → AnnexB .h265。

设计约束（沿用 docs/技术路线.md 的经验）：
- 64MB 读窗 + 未完 NAL 跨窗携带，绝不整载 3.4GB 文件；
- 音轨交错导致的链断走三级 resync：SEI 特征锚定（C 级 find）→
  4KB 字节步进 → 倍增步距重锚定探测，全部记录进报告；
- 每 16MB flush；进度回调 + cancel 标志。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from .hevc import (MB, au_longest_run, au_score, find_video_resync,
                   nal_chain, parse_pic_timing_nal, parse_sps,
                   poc_score_from_samples, probe_annexb, probe_length_size,
                   SEI_PT_PAT)
from .mp4 import check_moov, locate_mdat, resolve_mdat_end
from .params import donor_params, find_hvcC, parse_hvcC, param_annexb

START4 = b"\x00\x00\x00\x01"
READ_STEP = 8 * MB            # 单次补读步长
PROBE_WIN = 4 * MB            # 参数探测 / 重锚定探测窗口
BYTESTEP_RADIUS = 4 * 1024    # 字节步进 resync 半径（音频 chunk 量级）
MAX_NAL = 16 * MB

VALID_SEI_MAX = 4096          # pic_timing 解析的 NAL 长度上限
POC_SAMPLE_CAP = 4096         # POC 采样帧数上限
PROG_STEP = 4 * MB            # 进度回调节流


@dataclass
class ExtractOptions:
    out_dir: str | None = None
    resync_radius: int = 64 * 1024     # SEI 锚定 / 字节步进搜索上限
    gap_radius: int = 1 * MB           # 重锚定倍增步距上限
    window: int = 64 * MB              # 读窗覆盖目标
    flush_interval: int = 16 * MB
    ffprobe: bool = True               # 提取后用 ffprobe 校验输出
    borrow_params: bool = True         # 流内无 SPS 时从同目录完好 MP4 借参数集


@dataclass
class ExtractResult:
    input: str = ""
    output: str = ""
    report_path: str = ""
    status: str = ""          # ok / degenerate / no_data / cancelled / error
    error: str = ""
    filesize: int = 0
    codec: str = ""
    mode: str = ""            # length / annexb
    length_size: int = 0
    probe_off: int = 0
    mdat: dict = field(default_factory=dict)
    moov: dict = field(default_factory=dict)
    data_start: int = 0
    data_end: int = 0
    data_used: int = 0
    nals_written: int = 0
    frames: int = 0
    keyframes: int = 0
    idr: int = 0
    nal_hist: dict = field(default_factory=dict)
    resyncs: int = 0          # 小跳（正常音轨交错）
    gaps: int = 0             # 大跳重锚定（数据缺失/损坏）
    skipped_total: int = 0
    gap_events: list = field(default_factory=list)
    truncated_tail: bool = False
    sps: list = field(default_factory=list)
    params_source: str = ""   # 参数集来源："in-band" 或借用的文件名
    params_injected: bool = False
    au: dict = field(default_factory=dict)
    poc: dict = field(default_factory=dict)
    ffprobe: dict | None = None
    elapsed_s: float = 0.0

    def to_report(self) -> dict:
        return {
            "input": self.input, "filesize": self.filesize,
            "output": self.output, "status": self.status,
            "error": self.error,
            "codec": self.codec, "mode": self.mode,
            "length_size": self.length_size, "probe_off": self.probe_off,
            "mdat": self.mdat, "moov": self.moov,
            "data_start": self.data_start, "data_end": self.data_end,
            "data_used": self.data_used,
            "nals_written": self.nals_written,
            "frames": self.frames, "keyframes": self.keyframes,
            "idr": self.idr, "nal_hist": self.nal_hist,
            "resyncs": self.resyncs, "gaps": self.gaps,
            "skipped_bytes_total": self.skipped_total,
            "gap_events": self.gap_events,
            "truncated_tail": self.truncated_tail,
            "sps": self.sps,
            "params_source": self.params_source,
            "params_injected": self.params_injected,
            "au": self.au, "poc": self.poc,
            "ffprobe": self.ffprobe, "elapsed_s": round(self.elapsed_s, 3),
        }

    def summary(self) -> str:
        sps = self.sps[0] if self.sps else {}
        res = f"{self.input}：{self.status}"
        if self.params_injected:
            src = "自身moov" if Path(self.params_source).resolve() == \
                Path(self.input).resolve() else Path(self.params_source).name
            res += f" 参数集来源={src}"
        if self.codec:
            res += f" codec={self.codec} mode={self.mode} ls={self.length_size}"
        if sps.get("width"):
            res += f" {sps['width']}x{sps['height']}"
        if self.status == "ok":
            res += (f" 帧={self.frames} IDR={self.idr}"
                    f" au={self.au.get('score')} run={self.au.get('longest_run')}"
                    f" poc={self.poc.get('score')}"
                    f" resync={self.resyncs} gap={self.gaps}")
        if self.output:
            res += f"\n  输出：{self.output}"
        return res


def extract_file(inp, opts: ExtractOptions, progress_cb=None, cancel_cb=None,
                 message_cb=None) -> ExtractResult:
    """提取单个 MP4 的 HEVC 码流。返回 ExtractResult（含报告数据），
    报告 JSON 落盘在输出文件旁。"""
    t0 = time.time()
    inp = Path(inp)
    msg = message_cb or (lambda m: None)
    prog = progress_cb or (lambda p: None)

    def cancelled():
        return bool(cancel_cb and cancel_cb())

    r = ExtractResult(input=str(inp))
    try:
        r.filesize = inp.stat().st_size
        msg(f"开始：{inp.name}（{r.filesize} 字节）")

        # ---- 定位 mdat / moov 诊断
        loc = locate_mdat(inp)
        r.mdat = loc
        msg(f"mdat 定位：{loc.get('reason')}"
            + (f"，数据起点 0x{loc['data_start']:X}，声明 size {loc['declared_size']}"
               + ("（存疑）" if loc.get("dubious") else "") if loc.get("found") else ""))
        expected = None
        if loc.get("found") and loc.get("declared_size"):
            # 声明 size 含 box 头：moov 预期起点 = mdat box 起点 + size
            expected = loc["data_start"] - loc.get("header", 8) \
                + loc["declared_size"]
        moov = check_moov(inp, r.filesize, expected)
        r.moov = moov
        msg(f"moov 诊断：{moov['status']}"
            + (f"（{moov['detail']}）" if moov.get("detail") else ""))

        if not loc.get("found"):
            data_start, data_end = 0, r.filesize
            msg("未定位到 mdat，退化为全文件扫描")
        else:
            data_start = loc["data_start"]
            data_end, end_reason = resolve_mdat_end(loc, moov, r.filesize)
            msg(f"mdat 数据区 0x{data_start:X}-0x{data_end:X}（终点依据：{end_reason}）")
        r.data_start, r.data_end = data_start, data_end
        if data_end - data_start < 16:
            r.status = "no_data"
            _write_report(r, inp, opts)
            return r

        # ---- 参数探测
        with open(inp, "rb") as f:
            f.seek(data_start)
            head = f.read(min(PROBE_WIN, data_end - data_start))
        mode = "length"
        pr = probe_length_size(head, 0, len(head))
        if pr:
            r.length_size, r.codec, r.probe_off = pr[1], pr[2], pr[4]
            data_start += pr[4]
            msg(f"探测：codec={r.codec} lengthSize={r.length_size} "
                f"起始偏移 +{pr[4]}（锚定链 {pr[3]} NAL）")
        else:
            pa = probe_annexb(head, 0, len(head))
            if pa:
                mode, r.codec, r.probe_off = "annexb", pa[1], pa[2]
                data_start += pa[2]
                msg(f"length-prefix 探测失败，转 AnnexB 模式（codec={r.codec}）")
            else:
                r.status = "no_data"
                msg("起始区既非 length-prefixed 也非 AnnexB，未发现可用码流")
                _write_report(r, inp, opts)
                return r
        r.mode = mode
        r.data_start = data_start

        # ---- 输出路径
        out_dir = Path(opts.out_dir) if opts.out_dir else inp.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = ".h265" if r.codec == "h265" else ".h264"
        out_path = out_dir / (inp.stem + "_hevc_stream" + ext)
        k = 1
        while out_path.exists():
            out_path = out_dir / (f"{inp.stem}_hevc_stream_{k}{ext}")
            k += 1
        r.output = str(out_path)

        # ---- 参数集检查/借用
        # DJI 等录像的 VPS/SPS/PPS 可能只存在于被覆盖的 moov(hvcC) 中；
        # 带内无 SPS 的裸流解码器无法初始化（"PPS id out of range"）。
        borrow_blob = b""
        if opts.borrow_params and r.codec == "h265":
            types = []
            if mode == "length":
                _, _, types = nal_chain(head, r.probe_off, r.length_size,
                                        r.codec, len(head))
            if 33 in types:
                r.params_source = "in-band"
            else:
                # 优先用输入文件自身 moov 的 hvcC（moov 完好时最可靠），
                # 其次才从同目录其它完好 MP4 借
                nals = None
                donor = None
                if moov.get("status") in ("intact", "truncated"):
                    pl = find_hvcC(inp)
                    if pl:
                        nals = parse_hvcC(pl)
                        donor = inp
                if not nals or 33 not in nals:
                    found = donor_params(inp.parent, exclude=inp)
                    if found:
                        nals, donor = found
                if nals and 33 in nals:
                    borrow_blob = param_annexb(nals)
                    r.params_injected = True
                    r.params_source = str(donor)
                    sp = parse_sps(nals[33][0]) if nals.get(33) else None
                    if sp:
                        r.sps = [sp]
                    src = "自身 moov" if donor == inp else donor.name
                    msg(f"流内无 SPS，使用 {src} 的 hvcC 参数集"
                        + (f"（{sp['width']}x{sp['height']}）" if sp else ""))
                else:
                    msg("警告：流内无 SPS 且未找到任何可用 hvcC 参数集，"
                        "输出可能无法解码")

        # ---- 流式提取
        buf = bytearray()
        base = data_start            # buf[0] 的绝对文件偏移
        pos = data_start
        nals = frames = keyf = idr = resyncs = gaps = 0
        skipped_total = 0
        gap_events = []
        nal_hist = {}
        aus = []
        vcl_samples = []
        sps_list = []
        truncated_tail = False
        cancelled_flag = False
        last_flush = 0
        last_prog = data_start
        ls = r.length_size

        def fill(upto):
            """保证 buf 覆盖 [pos, min(upto, data_end))，返回实际覆盖终点。"""
            nonlocal buf, base
            need = min(upto, data_end)
            if base + len(buf) >= need:
                return need
            if pos < base:
                base = pos
                buf.clear()
            del buf[: pos - base]
            base = pos
            f.seek(base + len(buf))
            while base + len(buf) < need:
                chunk = f.read(min(READ_STEP, need - (base + len(buf))))
                if not chunk:
                    break
                buf += chunk
            return min(base + len(buf), need)

        def head_type(i, hard_rel):
            """校验 buf[i] 处 NAL 头，合法返回类型值，否则 None。"""
            b0 = buf[i]
            if b0 >= 0x80:
                return None
            if r.codec == "h265":
                t = (b0 >> 1) & 0x3F
                if t > 40 or i + 1 >= hard_rel or (buf[i + 1] & 0x07) != 1:
                    return None
                return t
            t = b0 & 0x1F
            if t == 0 or t > 9:
                return None
            return t

        def resync(from_pos):
            """链断恢复：SEI 锚定 → 字节步进 → 重锚定探测。
            返回新 pos 或 None（终止）。
            注意：fill 可能重切缓冲（base←pos），rel0 必须在 fill 后计算。"""
            nonlocal resyncs, gaps, skipped_total
            limit = min(from_pos + opts.resync_radius, data_end)
            fill(limit)
            rel0 = from_pos - base
            # ① pic_timing SEI 特征锚定（每帧一个 SEI，DJI 实测；C 级 find）
            find = buf.find
            p = rel0
            end_rel = min(len(buf), data_end - base)
            while True:
                i = find(SEI_PT_PAT, p, end_rel)
                if i < 0 or i + 8 > len(buf):
                    break
                p = i + 1
                if i >= ls and int.from_bytes(buf[i - ls:i], "big") != 8:
                    continue
                if buf[i + 7] != 0x80:            # rbsp trailing bits
                    continue
                cand = i - ls
                if cand >= rel0:
                    resyncs += 1
                    skipped_total += cand - rel0
                    gap_events.append({"at": from_pos, "skipped": cand - rel0,
                                       "how": "sei_anchor"})
                    return base + cand
            # ② 字节步进（小半径，音频 chunk 量级）
            rs = find_video_resync(buf, rel0, ls, r.codec,
                                   radius=min(BYTESTEP_RADIUS,
                                              opts.resync_radius))
            if rs is not None:
                resyncs += 1
                skipped_total += rs - rel0
                gap_events.append({"at": from_pos, "skipped": rs - rel0,
                                   "how": "resync"})
                return base + rs
            # ③ 重锚定：倍增步距探测（数据缺失/损坏区）
            jump = 256 * 1024
            while jump <= opts.gap_radius:
                p2 = from_pos + jump
                if p2 >= data_end:
                    break
                fill(p2 + PROBE_WIN)
                hb = min(base + len(buf), data_end)
                pr2 = probe_length_size(buf, p2 - base, hb - base)
                if pr2 and pr2[3] >= 2:
                    gaps += 1
                    skipped = p2 + pr2[4] - from_pos
                    skipped_total += skipped
                    gap_events.append({"at": from_pos, "skipped": skipped,
                                       "how": "reanchor"})
                    msg(f"链断 @0x{from_pos:X}：跳过 {skipped}B 重锚定")
                    return p2 + pr2[4]
                jump *= 2
            gaps += 1
            skipped = data_end - from_pos
            skipped_total += skipped
            gap_events.append({"at": from_pos, "skipped": skipped,
                               "how": "terminal"})
            msg(f"链断 @0x{from_pos:X}：{skipped}B 内无可用链，其后终止")
            return None

        with open(inp, "rb") as f, open(out_path, "wb") as out:
            if borrow_blob:
                out.write(borrow_blob)      # 参数集置于流头（VPS→SPS→PPS）
            while pos < data_end:
                if cancelled():
                    cancelled_flag = True
                    break
                fill(pos + opts.window)
                hard_rel = min(base + len(buf), data_end) - base
                if hard_rel <= pos - base:
                    break
                rel = pos - base
                if mode == "length":
                    broke = False
                    while True:
                        if rel + ls + 2 > hard_rel:
                            pos = base + rel
                            break
                        L = int.from_bytes(buf[rel:rel + ls], "big")
                        if L < 2 or L > MAX_NAL:
                            pos = base + rel
                            broke = True
                            break
                        nend_rel = rel + ls + L
                        if nend_rel > hard_rel:
                            # 跨窗：补数据。fill 会重切缓冲（base←pos），
                            # 之后必须以 pos（绝对偏移）重算全部相对量
                            nend_abs = pos + ls + L
                            fill(nend_abs)
                            hard_rel = min(base + len(buf), data_end) - base
                            rel = pos - base
                            nend_rel = rel + ls + L
                            if nend_abs > base + hard_rel:
                                truncated_tail = True
                                pos = data_end      # 尾帧被截断，其后已无数据
                                break
                        t = head_type(rel + ls, hard_rel)
                        if t is None:
                            pos = base + rel
                            broke = True
                            break
                        # ---- 采集与统计
                        nal_hist[t] = nal_hist.get(t, 0) + 1
                        if t <= 21:
                            frames += 1
                            if 16 <= t <= 21:
                                keyf += 1
                            if t in (19, 20):
                                idr += 1
                            if len(vcl_samples) < POC_SAMPLE_CAP:
                                vcl_samples.append(
                                    (t, bytes(buf[rel + ls:
                                                 min(rel + ls + 96, nend_rel)])))
                        if t == 39 and L <= VALID_SEI_MAX and len(aus) < (1 << 20):
                            pt = parse_pic_timing_nal(
                                bytes(buf[rel + ls:nend_rel]))
                            if pt:
                                aus.append(pt[0])
                        if t == 33 and len(sps_list) < 3:
                            s = parse_sps(bytes(buf[rel + ls:nend_rel]))
                            if s and s not in sps_list:
                                sps_list.append(s)
                                msg(f"SPS：{s['width']}x{s['height']} "
                                    f"位深 {s['bit_depth_luma']} "
                                    f"log2_poc={s['log2_max_poc_lsb']}")
                        # ---- 写出 AnnexB
                        out.write(START4)
                        out.write(buf[rel + ls:nend_rel])
                        nals += 1
                        if out.tell() - last_flush >= opts.flush_interval:
                            out.flush()
                            last_flush = out.tell()
                        rel = nend_rel
                        pos = base + rel
                    if broke:
                        newpos = resync(pos)
                        if newpos is None:
                            pos = data_end
                        else:
                            pos = newpos
                else:
                    # ---- AnnexB 模式：起始码扫描
                    sc = b"\x00\x00\x01"
                    while True:
                        j = buf.find(sc, rel, hard_rel)
                        if j < 0:
                            # 本窗无起始码：缓冲未到终点则续读重试
                            if base + hard_rel < data_end:
                                fill(pos + opts.window)
                                nh = min(base + len(buf), data_end) - base
                                if nh > hard_rel:
                                    hard_rel = nh
                                    rel = pos - base    # fill 可能重切缓冲
                                    continue
                            pos = base + hard_rel
                            broke = base + hard_rel < data_end
                            break
                        start = j + 3
                        nj = buf.find(sc, start, hard_rel)
                        pend = nj if nj >= 0 else hard_rel
                        pe = pend
                        for _ in range(3):        # 剥离属于下一起始码的尾部 0
                            if pe > start and buf[pe - 1] == 0:
                                pe -= 1
                            else:
                                break
                        t = head_type(start, hard_rel)
                        if t is not None and pe > start:
                            nal_hist[t] = nal_hist.get(t, 0) + 1
                            if t <= 21:
                                frames += 1
                                if 16 <= t <= 21:
                                    keyf += 1
                                if t in (19, 20):
                                    idr += 1
                                if len(vcl_samples) < POC_SAMPLE_CAP:
                                    vcl_samples.append(
                                        (t, bytes(buf[start:min(start + 96, pe)])))
                            if t == 39 and (pe - start) <= VALID_SEI_MAX \
                                    and len(aus) < (1 << 20):
                                pt = parse_pic_timing_nal(bytes(buf[start:pe]))
                                if pt:
                                    aus.append(pt[0])
                            out.write(START4)
                            out.write(buf[start:pe])
                            nals += 1
                            if out.tell() - last_flush >= opts.flush_interval:
                                out.flush()
                                last_flush = out.tell()
                            rel = pend
                            pos = base + rel
                        else:
                            rel = j + 1          # 假起始码：跳过继续找
                            pos = base + rel
                    if broke:
                        # AnnexB 恢复：向前在 gap_radius 内找下一个起始码聚集点
                        fill(pos + opts.gap_radius)
                        hb = min(base + len(buf), data_end)
                        pa2 = probe_annexb(buf, pos - base, hb - base)
                        if pa2:
                            gaps += 1
                            skipped = pos + pa2[2] - pos
                            skipped_total += skipped
                            gap_events.append({"at": pos, "skipped": skipped,
                                               "how": "annexb_reanchor"})
                            pos = base + pa2[2]
                        else:
                            pos = data_end
                # ---- 进度节流上报
                if pos - last_prog >= PROG_STEP or pos >= data_end:
                    last_prog = pos
                    done = pos - data_start
                    total = data_end - data_start
                    prog({"done": done, "total": total,
                          "speed": done / max(1e-6, time.time() - t0),
                          "nals": nals, "frames": frames,
                          "resyncs": resyncs, "gaps": gaps})

        # ---- 汇总统计
        r.data_used = pos - data_start
        r.nals_written = nals
        r.frames = frames
        r.keyframes = keyf
        r.idr = idr
        r.nal_hist = {str(k): v for k, v in sorted(nal_hist.items())}
        r.resyncs = resyncs
        r.gaps = gaps
        r.skipped_total = skipped_total
        r.gap_events = gap_events[:1000]
        r.truncated_tail = truncated_tail
        r.sps = sps_list
        score, amode = au_score(aus)
        r.au = {"samples": len(aus), "score": round(score, 4),
                "longest_run": au_longest_run(aus), "mode": amode}
        log2_hint = sps_list[0]["log2_max_poc_lsb"] if sps_list else None
        pscore, plog2, pused = poc_score_from_samples(vcl_samples, log2_hint)
        r.poc = {"sampled": pused, "score": round(pscore, 4), "log2": plog2}
        r.status = ("cancelled" if cancelled_flag
                    else "ok" if frames > 0
                    else "degenerate" if nals else "no_data")
        msg(f"提取完成：NAL {nals}，帧 {frames}（IDR {idr}），"
            f"resync {resyncs}，gap {gaps}，跳过 {skipped_total}B")

        # ---- ffprobe 校验
        if opts.ffprobe and r.status == "ok":
            from .validate import ffprobe_check
            r.ffprobe = ffprobe_check(out_path)
            fp = r.ffprobe or {}
            msg(f"ffprobe：{'通过 ' + str(fp.get('width')) + 'x' + str(fp.get('height')) if fp.get('ok') else '失败 ' + str(fp.get('error'))}")
    except Exception as e:                       # noqa: BLE001 —— 工具层兜底
        r.status = "error"
        r.error = f"{type(e).__name__}: {e}"
        msg(f"错误：{r.error}")
    r.elapsed_s = time.time() - t0
    _write_report(r, inp, opts)
    return r


def _write_report(r: ExtractResult, inp: Path, opts: ExtractOptions):
    out_dir = Path(opts.out_dir) if opts.out_dir else inp.parent
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        rp = out_dir / (inp.stem + "_hevc_stream.report.json")
        with open(rp, "w", encoding="utf-8") as f:
            json.dump(r.to_report(), f, ensure_ascii=False, indent=2)
        r.report_path = str(rp)
    except OSError:
        pass
