import datetime
from html import escape as h


class BriefingGenerator:
    """Briefing report renderer for Nordic HTML emails, Telegram HTML, and Markdown."""

    def __init__(self, node_name: str = "PVE"):
        self.node_name = node_name

    @staticmethod
    def _format_bytes(bytes_val: float) -> str:
        if not bytes_val or bytes_val <= 0:
            return "0 B"
        val = float(bytes_val)
        for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
            if val < 1024 or unit == "PB":
                return f"{val:.2f} {unit}"
            val /= 1024.0

    @staticmethod
    def _bytes_to_gb(v: float) -> str:
        return f"{(v or 0) / (1024 ** 3):.2f} GB"

    @staticmethod
    def _bytes_to_mb_s(v: float) -> str:
        return f"{(v or 0) / (1024 ** 2):.2f} MB/s"

    @staticmethod
    def _seconds_to_dhms(sec: int) -> str:
        if not sec:
            return "未知"
        d, rem = divmod(int(sec), 86400)
        hr, rem = divmod(rem, 3600)
        return f"{d}天 {hr}小时 {rem // 60}分" if d > 0 else f"{hr}小时 {rem // 60}分"

    @staticmethod
    def _get_pct_color(pct: float) -> str:
        return "#ef4444" if pct >= 85.0 else ("#f59e0b" if pct >= 70.0 else "#10b981")

    @staticmethod
    def _ts_hm(ts) -> str:
        return datetime.datetime.fromtimestamp(ts).strftime("%H:%M") if ts else "未知"

    def _peak(self, rrd: list, key: str, mode: str = "pct") -> tuple:
        valid = [r for r in rrd if r.get(key) is not None]
        if not valid:
            z = {"bytes": "0.00 GB", "rate": "0.00 MB/s"}.get(mode, "0.0%")
            return (z, z, z, "未知")
        hi, lo = max(valid, key=lambda x: x[key]), min(valid, key=lambda x: x[key])
        avg = sum(r[key] for r in valid) / len(valid)
        t = self._ts_hm(hi.get("time"))
        if mode == "rate":
            return (self._bytes_to_mb_s(hi[key]), self._bytes_to_mb_s(lo[key]), self._bytes_to_mb_s(avg), t)
        if mode == "bytes":
            return (self._bytes_to_gb(hi[key]), self._bytes_to_gb(lo[key]), self._bytes_to_gb(avg), t)
        s = 100 if mode == "ratio" else 1
        return (f"{hi[key] * s:.1f}%", f"{lo[key] * s:.1f}%", f"{avg * s:.1f}%", t)

    @staticmethod
    def _rrd_bytes(rrd: list, seconds: float) -> tuple:
        if not rrd or len(rrd) < 2:
            return (0.0, 0.0)
        rx = [r["netin"] for r in rrd if r.get("netin") is not None]
        tx = [r["netout"] for r in rrd if r.get("netout") is not None]
        return ((sum(rx) / len(rx)) * seconds if rx else 0.0, (sum(tx) / len(tx)) * seconds if tx else 0.0)

    def build_briefing_data(self, api_data: dict, hw_data: dict, health_data: dict, config: dict = None) -> dict:
        tr_cfg = (config or {}).get("traffic", {})
        node = api_data.get("node_status", {})
        rrd_hist = api_data.get("rrd_history", [])
        latest = api_data.get("latest_rrd", {})
        raw_st = api_data.get("storages") if api_data.get("storages") is not None else api_data.get("storage", [])

        storage_info = []
        for s in raw_st or []:
            if not isinstance(s, dict) or not s.get("active", True):
                continue
            tot, used = s.get("total", 0), s.get("used", 0)
            pct = round((used / tot * 100), 1) if tot else 0.0
            storage_info.append({
                "name": s.get("storage") or s.get("name", "Unknown"), "type": s.get("type", "Unknown"),
                "total_str": self._bytes_to_gb(tot), "used_str": self._bytes_to_gb(used),
                "avail_str": self._bytes_to_gb(s.get("avail", max(0, tot - used))),
                "pct": f"{pct:.1f}%", "pct_num": pct, "color": self._get_pct_color(pct),
            })

        temps = hw_data.get("temperatures", {})
        cpu_temp = temps.get("cpu_temp")
        disks_smart = []
        for d in hw_data.get("disks_smart", []):
            wear = d.get("wearout_remaining")
            wv = wear if isinstance(wear, (int, float)) else 100
            disks_smart.append({
                "device": d.get("device", "Unknown"), "model": d.get("model", "Disk"),
                "smart_passed": d.get("smart_passed", True),
                "health": d.get("health", "PASSED" if d.get("smart_passed", True) else "FAILED"),
                "wearout": wear if wear is not None else 100, "wearout_color": self._get_pct_color(100 - wv),
            })

        mem_tot, mem_used = node.get("memory", {}).get("total", 0), node.get("memory", {}).get("used", 0)
        swap_tot, swap_used = node.get("swap", {}).get("total", 0), node.get("swap", {}).get("used", 0)
        mem_pct = (mem_used / mem_tot * 100) if mem_tot else 0.0
        swap_pct = (swap_used / swap_tot * 100) if swap_tot else 0.0
        cpu_pct = node.get("cpu", 0) * 100

        c_hi, c_lo, c_avg, c_t = self._peak(rrd_hist, "cpu", "ratio")
        m_hi, m_lo, m_avg, m_t = self._peak(rrd_hist, "memused", "bytes")
        m_hist = [r["memused"] for r in rrd_hist if r.get("memused") is not None]
        rx_hi, _, rx_avg, rx_t = self._peak(rrd_hist, "netin", "rate")
        tx_hi, _, tx_avg, _ = self._peak(rrd_hist, "netout", "rate")
        ld_items = [r for r in rrd_hist if r.get("loadavg") is not None]
        lds = [r["loadavg"] for r in ld_items]
        ld_hi = max(ld_items, key=lambda x: x["loadavg"]) if ld_items else {}

        valid_vms = [v for v in api_data.get("vms", []) if v.get("template") != 1]
        valid_lxcs = [c for c in api_data.get("lxcs", []) if c.get("template") != 1]
        all_guests = valid_vms + valid_lxcs
        running = [g for g in all_guests if g.get("status") == "running"]
        vm_rrds = api_data.get("vm_rrds", {})

        top_guests, vm_net = [], []
        for g in running:
            gid, gname = g.get("vmid") or g.get("id"), g.get("name", "Unknown")
            gtype = "LXC" if (g.get("type") == "lxc" or g in valid_lxcs) else "VM"
            gm, gmax = g.get("mem", 0), g.get("maxmem", 1)
            gm_s, gmax_s = self._bytes_to_gb(gm), self._bytes_to_gb(gmax)
            v_rrd = vm_rrds.get(gid, {})
            d_rrd = v_rrd.get("day", [])
            vc = [r for r in d_rrd if r.get("cpu") is not None]
            vm = [r for r in d_rrd if r.get("mem") is not None and r.get("mem") > 0]
            hi_c = max(vc, key=lambda x: x["cpu"]) if vc else None
            hi_m = max(vm, key=lambda x: x["mem"]) if vm else None
            lo_m = min(vm, key=lambda x: x["mem"]) if vm else None

            top_guests.append({
                "id": gid, "name": gname, "type": gtype,
                "mem_str": f"{gm_s} / {gmax_s}", "mem_pct": round((gm / gmax * 100), 1) if gmax else 0.0,
                "cpu_max": f"{hi_c['cpu'] * 100:.1f}%" if hi_c else "0.0%",
                "cpu_avg": f"{sum(r['cpu'] * 100 for r in vc) / len(vc):.1f}%" if vc else "0.0%",
                "cpu_time": self._ts_hm(hi_c.get("time")) if hi_c else "未知",
                "mem_max": self._bytes_to_gb(hi_m["mem"]) if hi_m else gm_s,
                "mem_min": self._bytes_to_gb(lo_m["mem"]) if lo_m else gm_s,
                "mem_time": self._ts_hm(hi_m.get("time")) if hi_m else "未知",
            })
            d_rx, d_tx = self._rrd_bytes(d_rrd, 86400.0)
            w_rx, w_tx = self._rrd_bytes(v_rrd.get("week", []), 7 * 86400.0)
            m_rx, m_tx = self._rrd_bytes(v_rrd.get("month", []), 30 * 86400.0)
            t_rx, t_tx = g.get("netin", 0), g.get("netout", 0)
            vm_net.append({
                "id": gid, "name": gname, "type": gtype, "sort_key": d_rx + d_tx,
                "day_rx_str": self._format_bytes(d_rx), "day_tx_str": self._format_bytes(d_tx), "day_total_str": self._format_bytes(d_rx + d_tx),
                "week_rx_str": self._format_bytes(w_rx), "week_tx_str": self._format_bytes(w_tx), "week_total_str": self._format_bytes(w_rx + w_tx),
                "month_rx_str": self._format_bytes(m_rx), "month_tx_str": self._format_bytes(m_tx), "month_total_str": self._format_bytes(m_rx + m_tx),
                "total_rx_str": self._format_bytes(t_rx), "total_tx_str": self._format_bytes(t_tx), "total_str": self._format_bytes(t_rx + t_tx),
            })
        vm_net.sort(key=lambda x: x["sort_key"], reverse=True)

        ci = node.get("cpuinfo", {})
        return {
            "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "node_name": self.node_name, "uptime": self._seconds_to_dhms(node.get("uptime", 0)),
            "cpu_usage": f"{cpu_pct:.1f}%", "cpu_usage_num": round(cpu_pct, 1),
            "cpu_temp": f"{cpu_temp}°C" if isinstance(cpu_temp, (int, float)) else "未检测到",
            "cpu_temp_val": cpu_temp if isinstance(cpu_temp, (int, float)) else None,
            "nvme_temps": temps.get("nvme_temps", {}),
            "mem_used_str": self._bytes_to_gb(mem_used), "mem_total_str": self._bytes_to_gb(mem_tot),
            "mem_percent": f"{mem_pct:.1f}%", "mem_percent_num": round(mem_pct, 1),
            "swap_used_str": self._bytes_to_gb(swap_used), "swap_total_str": self._bytes_to_gb(swap_tot),
            "swap_percent": f"{swap_pct:.1f}%", "swap_percent_num": round(swap_pct, 1),
            "net_in_str": self._bytes_to_mb_s(latest.get("netin", 0)), "net_out_str": self._bytes_to_mb_s(latest.get("netout", 0)),
            "disk_read_str": self._bytes_to_mb_s(latest.get("diskread", 0)), "disk_write_str": self._bytes_to_mb_s(latest.get("diskwrite", 0)),
            "total_guests": len(all_guests), "running_count": len(running), "stopped_count": len(all_guests) - len(running),
            "vm_count": len(valid_vms), "lxc_count": len(valid_lxcs),
            "cpu_model": ci.get("model", ""), "cpu_cores": ci.get("cores", ""), "cpu_threads": ci.get("cpus", ""),
            "kernel_ver": node.get("current-kernel", {}).get("release", "") or node.get("kversion", ""),
            "pve_ver": node.get("pveversion", ""),
            "cpu_stats_24h": {"max": c_hi, "min": c_lo, "avg": c_avg, "peak_time": c_t},
            "mem_stats_24h": {"max": m_hi, "min": m_lo, "avg": m_avg, "peak_time": m_t, "max_pct": f"{(max(m_hist) / mem_tot * 100):.1f}%" if (m_hist and mem_tot) else "0.0%"},
            "load_stats_24h": {"max": f"{max(lds):.2f}" if lds else "0.00", "min": f"{min(lds):.2f}" if lds else "0.00", "avg": f"{sum(lds)/len(lds):.2f}" if lds else "0.00", "peak_time": self._ts_hm(ld_hi.get("time"))},
            "net_stats_24h": {"max_rx": rx_hi, "max_tx": tx_hi, "avg_rx": rx_avg, "avg_tx": tx_avg, "rx_peak_time": rx_t},
            "top_guests": top_guests, "vm_net_stats": vm_net, "storage_info": storage_info,
            "disks_smart": disks_smart, "usb_devices": api_data.get("usb_devices", []),
            "ups": hw_data.get("ups", {}), "oom_events": health_data.get("recent_oom_events", []),
            "show_daily": tr_cfg.get("show_daily", True), "show_weekly": tr_cfg.get("show_weekly", True),
            "show_monthly": tr_cfg.get("show_monthly", True), "show_total": tr_cfg.get("show_total", True),
        }

    def generate_telegram_html(self, data: dict) -> str:
        c24, m24, l24, n24 = data["cpu_stats_24h"], data["mem_stats_24h"], data["load_stats_24h"], data["net_stats_24h"]
        lines = [
            f"📊 <b>PVE 每日简报 · {h(str(data['node_name']))}</b>",
            f"<code>{h(data['time'])}</code>  ·  在线 {h(data['uptime'])}",
            f"🟢 {data['running_count']} 运行   🔴 {data['stopped_count']} 停止", "",
            "<b>宿主机概览</b>",
            f"CPU 使用率  <code>{data['cpu_usage']}</code> | 温度 <code>{h(str(data['cpu_temp']))}</code>",
            f"内存        <code>{data['mem_used_str']} / {data['mem_total_str']}</code> ({data['mem_percent']})",
            f"Swap        <code>{data['swap_used_str']} / {data['swap_total_str']}</code> ({data['swap_percent']})", "",
            "<b>24 小时峰值</b>",
            f"CPU <code>{c24['max']}</code> @{c24['peak_time']} (均 {c24['avg']}) · 内存 <code>{m24['max']}</code> @{m24['peak_time']}",
            f"负载 <code>{l24['max']}</code> @{l24['peak_time']} · 网络 ↓<code>{n24['max_rx']}</code> ↑<code>{n24['max_tx']}</code>",
        ]
        if data["storage_info"]:
            lines.extend(["", "<b>存储池</b>"] + [f"• <b>{h(s['name'])}</b> {s['pct']} · {s['used_str']} / {s['total_str']} · 余 {s['avail_str']}" for s in data["storage_info"]])
        net_by_id = {str(n["id"]): n for n in data["vm_net_stats"]}
        if data["top_guests"]:
            lines.extend(["", "<b>虚拟机 / 容器</b>"])
            for g in data["top_guests"]:
                lines.append(f"• <b>[{g['id']}] {h(g['name'])}</b> · 内存 {g['mem_str']} · CPU 24h {g['cpu_max']} (均 {g['cpu_avg']})")
                n = net_by_id.get(str(g["id"]))
                if n:
                    for flag, lbl, rx_k, tx_k in (("show_daily", "今日", "day_rx_str", "day_tx_str"), ("show_weekly", "本周", "week_rx_str", "week_tx_str"), ("show_monthly", "本月", "month_rx_str", "month_tx_str"), ("show_total", "累计", "total_rx_str", "total_tx_str")):
                        if data.get(flag, True):
                            lines.append(f"  {lbl} ↓ {n[rx_k]} ↑ {n[tx_k]}")
        if data["usb_devices"]:
            lines.extend(["", "<b>外接设备</b>"] + [f"• {h(u['name'])} · <code>{h(u['id'])}</code> · {h(u['speed'])}{(' → ' + h(u['passthrough'])) if u.get('passthrough') else ''}" for u in data["usb_devices"]])
        lines.extend(["", "<i>pveMonitor · 自动生成</i>"])
        return "\n".join(lines)

    def generate_markdown(self, data: dict) -> str:
        c24, m24, l24, n24 = data["cpu_stats_24h"], data["mem_stats_24h"], data["load_stats_24h"], data["net_stats_24h"]
        storage_md = "\n".join(f"• **{s['name']}** ({s['type']}): {s['used_str']} / {s['total_str']} ({s['pct']}, 余 {s['avail_str']})" for s in data["storage_info"]) or "• 无可用存储池数据"
        disks_md = ("\n🛡️ **硬盘健康**:\n" + "\n".join(f"• **{d['device']}** ({d['model']}): SMART {d['health']} | 剩余寿命 {d['wearout']}%" for d in data["disks_smart"]) + "\n") if data["disks_smart"] else ""
        guests_md = "\n".join(f"  {i}. [{g['id']}] {g['name']} | 内存 {g['mem_str']} | 24h CPU 峰值 {g['cpu_max']} (@{g['cpu_time']}, 均 {g['cpu_avg']})" for i, g in enumerate(data["top_guests"], 1)) or "  无运行中的虚拟机/容器"
        net_blocks = []
        for i, n in enumerate(data["vm_net_stats"], 1):
            rows = [f"  {i}. [{n['id']}] {n['name']}"]
            for flag, lbl, rx_k, tx_k, tot_k in (("show_daily", "今日24h", "day_rx_str", "day_tx_str", "day_total_str"), ("show_weekly", "本周7d", "week_rx_str", "week_tx_str", "week_total_str"), ("show_monthly", "本月30d", "month_rx_str", "month_tx_str", "month_total_str"), ("show_total", "开机累计", "total_rx_str", "total_tx_str", "total_str")):
                if data.get(flag, True):
                    rows.append(f"     • {lbl}: ⬇️ {n[rx_k]} | ⬆️ {n[tx_k]} (共: {n[tot_k]})")
            net_blocks.append("\n".join(rows))
        vm_net_md = "\n".join(net_blocks) or "  暂未开启任何网络流量维度"
        return (
            f"📊 **PVE 节点状态简报 ({data['node_name']})**\n📅 {data['time']} | ⏱️ 在线: {data['uptime']}\n\n"
            f"🌡️ **硬件**: CPU {data['cpu_usage']} / {data['cpu_temp']} | NVMe: {data['nvme_temps'] or '常温'}\n"
            f"🧠 **内存**: RAM {data['mem_used_str']}/{data['mem_total_str']} ({data['mem_percent']}) | Swap {data['swap_used_str']}/{data['swap_total_str']} ({data['swap_percent']})\n"
            f"📈 **实时吞吐**: 网络 ⬇️ {data['net_in_str']} ⬆️ {data['net_out_str']} | 磁盘 读 {data['disk_read_str']} 写 {data['disk_write_str']}\n\n"
            f"💾 **存储池**:\n{storage_md}\n{disks_md}\n"
            f"📊 **24h 极值**: CPU 峰 {c24['max']}(@{c24['peak_time']}) 均 {c24['avg']} | 内存峰 {m24['max']}({m24['max_pct']}) | Load 峰 {l24['max']} | 网络 ⬇️{n24['max_rx']} ⬆️{n24['max_tx']}\n\n"
            f"🌐 **实例流量**:\n{vm_net_md}\n\n"
            f"📦 **运行实例 ({data['running_count']}/{data['total_guests']})**:\n{guests_md}"
        )

    def generate_html(self, data: dict, theme: str = "nordic") -> str:
        """Render Nordic Warm Paper responsive HTML email."""
        node = h(str(data["node_name"]))
        c24, m24, l24, n24 = data["cpu_stats_24h"], data["mem_stats_24h"], data["load_stats_24h"], data["net_stats_24h"]
        st_html = "".join(f'<div class="b"><div class="fb"><b>💾 {h(s["name"])} ({h(s["type"])})</b><b style="color:{s["color"]}">{s["pct"]}</b></div><div class="tr" style="margin:8px 0"><div class="tb" style="width:{s["pct_num"]}%;background:{s["color"]}"></div></div><div class="fb sm"><span>已用 {s["used_str"]} / {s["total_str"]}</span><span style="color:#245237">剩余 {s["avail_str"]}</span></div></div>' for s in data["storage_info"])
        sm_html = "".join(f'<div class="b"><div class="fb"><b>💽 {h(d["device"])} · {h(d["model"])}</b><span style="color:#245237">SMART {h(str(d["health"]))} · 耐久 {d["wearout"]}%</span></div></div>' for d in data["disks_smart"])
        g_html = ('<div class="ch">IV. 实例名录</div>' + "".join(f'<div class="b"><div class="fb"><b>[{g["id"]}] {h(g["name"])} ({g["type"]})</b><span style="color:#245237">● 运行中</span></div><div class="sm" style="margin-top:4px">内存: {g["mem_str"]} · 24h CPU 峰值: {g["cpu_max"]}</div></div>' for g in data["top_guests"])) if data["top_guests"] else ""
        u_html = ('<div class="ch">V. 外接硬件设备</div>' + "".join(f'<div class="b sm">🔌 <b>{h(u["name"])}</b> (<code>{h(u["id"])}</code>) · {h(u["speed"])} · {("直通 → " + h(u["passthrough"])) if u.get("passthrough") else "本地挂载"}</div>' for u in data["usb_devices"])) if data["usb_devices"] else ""
        return (
            f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Proxmox VE 每日简报 · {node}</title><style>'
            'body{background:#f4efe6;color:#2c2824;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,serif;margin:0;padding:20px 10px}'
            '.c{max-width:660px;margin:0 auto;background:#faf8f5;border-radius:14px;border:1px solid #e7dfd5;overflow:hidden}'
            '.hd{padding:24px 28px 18px;background:#fdfbf7;border-bottom:1px solid #ede5da}.ct{padding:22px 28px}'
            '.ch{font-size:11.5px;font-weight:700;color:#8c7355;letter-spacing:.1em;margin:20px 0 10px;border-bottom:1px solid #ede5da;padding-bottom:6px}'
            '.g{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:14px}.b{background:#fff;border:1px solid #e7dfd5;border-radius:10px;padding:12px 14px;margin-bottom:10px}'
            '.fb{display:flex;justify-content:space-between;align-items:center}.sm{font-size:12px;color:#7d7265}'
            '.num{font-size:21px;font-weight:700;margin:6px 0}.tr{width:100%;height:6px;background:#eee8de;border-radius:999px;overflow:hidden}.tb{height:100%;border-radius:999px}'
            '.tag{display:inline-block;padding:4px 10px;border-radius:6px;font-size:11.5px;font-weight:600;background:#eee8de;color:#4a3e31;margin-right:6px}'
            '.ft{padding:18px;background:#f4efe6;border-top:1px solid #ede5da;font-size:12px;color:#8c7355;text-align:center}'
            f'</style></head><body><div class="c"><div class="hd"><div class="sm" style="letter-spacing:.12em">SYSTEM REPORT · 每日公报</div>'
            f'<h1 style="font-size:22px;margin:6px 0">Proxmox VE 每日简报 · {node}</h1><div class="sm">生成时间: {h(data["time"])} · 在线: {h(data["uptime"])}</div>'
            f'<div style="margin-top:10px"><span class="tag" style="background:#e3ede6;color:#245237">🌿 运行中: {data["running_count"]} 台</span><span class="tag">停止: {data["stopped_count"]} 台</span><span class="tag">共 {data["total_guests"]} 台</span></div></div>'
            f'<div class="ct"><div class="ch" style="margin-top:0">I. 宿主机性能态势</div><div class="g">'
            f'<div class="b" style="margin:0"><div class="fb sm"><span>CPU 使用率</span><span>峰 {c24["max"]}</span></div><div class="num" style="color:#4a6b82">{data["cpu_usage"]}</div><div class="tr"><div class="tb" style="width:{data["cpu_usage_num"]}%;background:#4a6b82"></div></div><div class="fb sm" style="margin-top:6px"><span>24h 均值</span><b>{c24["avg"]}</b></div></div>'
            f'<div class="b" style="margin:0"><div class="fb sm"><span>核心温度</span><span>{h(str(data["cpu_temp"]))}</span></div><div class="num" style="color:#245237">{h(str(data["cpu_temp"]))}</div><div class="tr"><div class="tb" style="width:{data["cpu_temp_val"] or 45}%;background:#3b7a57"></div></div><div class="fb sm" style="margin-top:6px"><span>状态</span><b>正常</b></div></div>'
            f'<div class="b" style="margin:0"><div class="fb sm"><span>物理内存</span><span>{data["mem_percent"]}</span></div><div class="num" style="color:#9c5835">{data["mem_used_str"]}</div><div class="tr"><div class="tb" style="width:{data["mem_percent_num"]}%;background:#9c5835"></div></div><div class="fb sm" style="margin-top:6px"><span>总计</span><b>{data["mem_total_str"]}</b></div></div>'
            f'<div class="b" style="margin:0"><div class="fb sm"><span>交换分区 Swap</span><span>{data["swap_percent"]}</span></div><div class="num" style="color:#554a3e">{data["swap_used_str"]}</div><div class="tr"><div class="tb" style="width:{data["swap_percent_num"] or 2}%;background:#3b7a57"></div></div><div class="fb sm" style="margin-top:6px"><span>总计</span><b>{data["swap_total_str"]}</b></div></div>'
            f'</div><div class="ch">II. 24 小时峰值性能</div><div class="b" style="font-size:13px;line-height:1.8">'
            f'<div>• CPU: 🔺 <b>{c24["max"]}</b> (@{c24["peak_time"]}) · 均值 {c24["avg"]}</div>'
            f'<div>• 内存: 🔺 <b>{m24["max"]}</b> (@{m24["peak_time"]}) · {m24["max_pct"]}</div>'
            f'<div>• Load: 🔺 <b>{l24["max"]}</b> (@{l24["peak_time"]}) · 均值 {l24["avg"]}</div>'
            f'<div>• 网络: ⬇️ {n24["max_rx"]} · ⬆️ {n24["max_tx"]}</div></div>'
            f'<div class="ch">III. 存储池容量与固态损耗</div>{st_html}{sm_html}{g_html}{u_html}</div>'
            f'<div class="ft">PROXMOX VE MONITOR · NORDIC EDITORIAL · NODE {node}</div></div></body></html>'
        )

    def generate_alert_html(self, alert: dict, node_name: str = "PVE") -> str:
        """Render responsive alert card HTML for email dispatch."""
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        title, content, key, node = h(alert.get("title", "系统异常告警")), h(alert.get("content", "")), alert.get("key", ""), h(node_name)
        crit = any(tag in key for tag in ("temp", "oom", "storage_crit"))
        level = "CRITICAL 紧急预警" if crit else "WARNING 运行预警"
        bg = "linear-gradient(135deg,#ef4444,#dc2626)" if crit else "linear-gradient(135deg,#f59e0b,#d97706)"
        bc, box = ("#fecaca", "#fef2f2") if crit else ("#fde68a", "#fffbeb")
        tips_map = (
            ("cpu_temp", ("检查散热风扇与风道积灰", "执行 <code>htop</code> 排查高负载进程")),
            ("nvme_temp", ("检查 NVMe 散热片接触情况", "排查是否有持续密集写入任务")),
            ("storage_", ("检查存储池快照、孤立卷或大体积备份", "执行 <code>lvs</code> / <code>df -h</code> 核查空间并清理扩容")),
            ("memory", ("排查内存占用最高的 VM/CT 实例", "评估动态内存配额或内存泄漏")),
            ("swap", ("排查内存占用最高的 VM/CT 实例", "评估是否需要调整内存配额")),
            ("vm_stopped", ("查看实例任务日志与底层存储池状态", "确认正常后执行 <code>qm start</code> / <code>pct start</code>")),
            ("oom", ("执行 <code>journalctl -k</code> 查看被 OOM 终止的进程", "适度增加内存配额或降低并发")),
        )
        tips = next((t for p, t in tips_map if p in key), ("请尽快登录 PVE Web 平台或 SSH 排查异常",))
        tips_html = "".join(f"<li>{t}</li>" for t in tips)
        return (
            f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>⚠️ {title}</title></head>'
            f'<body style="background:#f3f4f6;color:#1f2937;font-family:-apple-system,sans-serif;margin:0;padding:20px 10px">'
            f'<div style="max-width:620px;margin:0 auto;background:#fff;border-radius:14px;border:1px solid {bc};overflow:hidden">'
            f'<div style="background:{bg};padding:22px 26px;color:#fff"><div style="font-size:11px;font-weight:700">{level}</div><h1 style="font-size:21px;margin:6px 0 0">{title}</h1></div>'
            f'<div style="padding:22px 26px"><div style="background:{box};border:1px solid {bc};border-radius:10px;padding:14px;margin-bottom:16px;font-size:13px;line-height:1.8">'
            f'<div><b>监控节点</b>: {node}</div><div><b>预警详情</b>: {content}</div><div><b>检测时间</b>: {now_str}</div></div>'
            f'<ol style="margin:0;padding-left:18px;font-size:13px;color:#4b5563;line-height:1.7">{tips_html}</ol></div>'
            f'<div style="padding:14px;background:#fafafa;border-top:1px solid #f3f4f6;font-size:12px;color:#9ca3af;text-align:center">pveMonitor 告警引擎自动推送</div></div></body></html>'
        )
