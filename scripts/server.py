#!/usr/bin/env python3
"""visual-reply 本地预览服务 v7（纯标准库，多会话工作台 + 实时面板）。

三种渲染模式：
    md     兼容模式：阅读 / 脑图 / 分屏
    json   Visual Canvas 交互画布：kpis / graph / comparison / bento / steps /
           table / chart / prose
    html   HTML Artifact 沙箱：iframe 渲染 + 源码查看

接口：
    GET  /                                  单页 HTML（多会话工作台 + 实时面板）
    GET  /api/latest                        最新内容 {version, format, title, content, mtime, updated_at}
    GET  /api/history                       最近 20 条历史（v3 投影）
    GET  /api/history/<file>                单条历史
    GET  /api/sessions                      会话列表（置顶优先，seq 倒序）+ boards
    GET  /api/sessions/<sid>/replies        某会话的回复轮次（最新在前）
    GET  /api/sessions/<sid>/replies/<rid>  单条回复（含正文）
    GET  /api/boards                        实时面板列表（置顶优先，seq 倒序）
    GET  /api/boards/<bid>                  单块面板（含正文）
    GET  /api/feed?limit=50                 跨会话全局时间线（只含回复，不含面板）
    GET  /api/state?since=<seq>             增量补播事件（回复 + 面板）
    GET  /api/events                        SSE 实时推送（event: reply / board）
    POST /api/notify                        唤醒 SSE（发布后立即刷新）
    POST /api/sessions/<sid>                更新 label / pinned
    POST /api/boards/<bid>                  更新面板 label / pinned
    GET  /artifact/latest                   HTML 原文（供 iframe 加载）
    GET  /artifact/history/<file>           历史 HTML 原文
    GET  /artifact/session/<sid>/<rid>      会话回复的 HTML 原文
    GET  /artifact/board/<bid>              面板的 HTML 原文
    GET  /healthz                           健康检查（含 version）
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import signal
import sys
import threading
import time
from datetime import datetime
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vr_store  # noqa: E402  - 保证按路径加载时也能 import

DEFAULT_PORT = 18765
DEFAULT_CACHE_DIR = Path("~/.cache/agent-visual-reply").expanduser()
SERVICE_NAME = "visual-reply"
VERSION = 7
HISTORY_LIMIT = 20
REPLY_LIMIT = 200
FEED_LIMIT = 50
SSE_CLIENTS = 32
SSE_QUEUE = 64
SSE_POLL = 0.35
SSE_KEEPALIVE = 20.0

FORMAT_EXT = {"md": ".md", "json": ".json", "html": ".html"}
EXT_FORMAT = {".md": "md", ".json": "json", ".html": "html"}

PAGE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Visual Reply</title>
<style>
* { box-sizing: border-box; }
[hidden] { display: none !important; }
:root {
  color-scheme: light;
  --bg: #ffffff;
  --bg-soft: #f6f8fa;
  --bg-elev: #ffffff;
  --rail-bg: #f8fafc;
  --rail-w: 260px;
  --fg: #1f2328;
  --fg-muted: #6b7280;
  --border: #eaeef2;
  --border-strong: #d8dee4;
  --accent: #0f766e;
  --accent-soft: rgba(15, 118, 110, .10);
  --accent-fg: #ffffff;
  --code-bg: #f6f8fa;
  --table-head: #f2f5f8;
  --table-alt: #fafbfc;
  --shadow: 0 4px 14px rgba(15, 23, 42, .10);
  --ok: #16a34a;
  --warn: #d97706;
  --err: #dc2626;
  --info: #0284c7;
  --s1: 8px;
  --s2: 16px;
  --s3: 24px;
  --s4: 32px;
  --s5: 40px;
  --radius-sm: 8px;
  --radius: 12px;
  --radius-lg: 16px;
  --vc-0: #0f766e;
  --vc-1: #0284c7;
  --vc-2: #16a34a;
  --vc-3: #d97706;
  --vc-4: #7e22ce;
  --vc-5: #dc2626;
}
html[data-theme="dark"] {
  color-scheme: dark;
  --bg: #0d1117;
  --bg-soft: #161b22;
  --bg-elev: #161b22;
  --rail-bg: #090d13;
  --fg: #e6edf3;
  --fg-muted: #8b949e;
  --border: #21262d;
  --border-strong: #30363d;
  --accent: #2dd4bf;
  --accent-soft: rgba(45, 212, 191, .14);
  --accent-fg: #0d1117;
  --code-bg: #161b22;
  --table-head: #161b22;
  --table-alt: #11161d;
  --shadow: 0 4px 14px rgba(0, 0, 0, .45);
  --ok: #3fb950;
  --warn: #d29922;
  --err: #f85149;
  --info: #38bdf8;
  --vc-0: #2dd4bf;
  --vc-1: #38bdf8;
  --vc-2: #3fb950;
  --vc-3: #d29922;
  --vc-4: #c084fc;
  --vc-5: #f85149;
}
html, body { height: 100%; }
body {
  margin: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg);
  color: var(--fg);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  font-size: 15px;
  -webkit-font-smoothing: antialiased;
}
#topbar {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: nowrap;
  height: 48px;
  padding: 0 14px;
  background: var(--bg);
  border-bottom: 1px solid var(--border);
  z-index: 46;
}
.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--fg-muted);
  cursor: pointer;
  flex: 0 0 auto;
  transition: background .15s, color .15s, border-color .15s;
}
.icon-btn:hover { background: var(--bg-soft); color: var(--fg); border-color: var(--border); }
#more-btn[aria-expanded="true"] { background: var(--accent-soft); color: var(--accent); border-color: color-mix(in srgb, var(--accent) 30%, transparent); }
.topbar-crumb {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1 1 auto;
}
.crumb-proj {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--fg-muted);
  max-width: 160px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.crumb-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--accent); flex: 0 0 auto; }
.crumb-sep { color: var(--border-strong); font-size: 13px; flex: 0 0 auto; user-select: none; }
.doc { min-width: 0; flex: 0 1 auto; display: flex; align-items: baseline; gap: 8px; max-width: min(52vw, 560px); }
.doc-title { font-size: 13.5px; font-weight: 620; color: var(--fg); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.doc-sub { font-size: 11.5px; color: var(--fg-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; opacity: .82; }
.topbar-end { display: flex; align-items: center; gap: 6px; flex: 0 0 auto; }
.spacer { flex: 1 1 auto; }
button, select {
  font: inherit;
  font-size: 12.5px;
  color: var(--fg);
  background: var(--bg-soft);
  border: 1px solid var(--border-strong);
  border-radius: 9px;
  padding: 6px 10px;
  cursor: pointer;
  transition: background .15s, border-color .15s, color .15s;
}
button:hover, select:hover { border-color: var(--accent); }
button:focus-visible, select:focus-visible { outline: 2px solid var(--accent-soft); outline-offset: 1px; }
#back-btn {
  padding: 5px 11px;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 35%, transparent);
}
#history-select { width: 100%; max-width: none; }
.seg { display: flex; gap: 2px; padding: 2px; background: var(--bg-soft); border: 1px solid var(--border); border-radius: 9px; }
.seg button { flex: 1 1 auto; border: 0; background: transparent; color: var(--fg-muted); font-weight: 550; padding: 5px 10px; border-radius: 7px; font-size: 12px; }
.seg button[data-active="true"] { background: var(--bg-elev); color: var(--fg); box-shadow: 0 1px 2px rgba(0, 0, 0, .10); }
.status {
  display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px; color: var(--fg-muted);
  white-space: nowrap; padding: 4px 6px; border-radius: 999px;
}
.status i { width: 7px; height: 7px; border-radius: 50%; background: var(--ok); }
.status[data-state="online"] span { display: none; }
.status[data-state="offline"] { color: var(--err); background: color-mix(in srgb, var(--err) 10%, transparent); padding: 3px 9px; }
.status[data-state="offline"] i { background: var(--err); box-shadow: 0 0 0 3px rgba(220, 38, 38, .14); }
.status[data-state="stale"] { color: var(--warn); background: color-mix(in srgb, var(--warn) 10%, transparent); padding: 3px 9px; }
.status[data-state="stale"] i { background: var(--warn); box-shadow: 0 0 0 3px rgba(217, 119, 6, .14); }
.more-wrap { position: relative; }
#menu-backdrop {
  position: fixed; inset: 0; z-index: 44; background: transparent;
}
#more-menu {
  position: absolute; top: calc(100% + 8px); right: 0; width: min(296px, calc(100vw - 24px));
  max-width: calc(100vw - 24px);
  padding: 12px; border-radius: 14px;
  background: var(--bg-elev); border: 1px solid var(--border-strong);
  box-shadow: 0 14px 36px rgba(15, 23, 42, .16);
  display: flex; flex-direction: column; gap: 12px; z-index: 48;
}
html[data-theme="dark"] #more-menu { box-shadow: 0 16px 40px rgba(0, 0, 0, .55); }
.menu-group { display: flex; flex-direction: column; gap: 6px; }
.menu-label { font-size: 10.5px; font-weight: 650; letter-spacing: .06em; text-transform: uppercase; color: var(--fg-muted); }
.menu-row { display: flex; align-items: center; gap: 8px; }
.menu-row button { flex: 1 1 auto; text-align: center; font-size: 12px; padding: 6px 10px; }
.menu-meta { padding-top: 8px; border-top: 1px solid var(--border); font-size: 11px; color: var(--fg-muted); line-height: 1.5; word-break: break-word; }
#stage { flex: 1 1 auto; display: flex; min-height: 0; min-width: 0; overflow: hidden; }
.pane { position: relative; min-width: 0; }
#reading-pane { flex: 1 1 auto; overflow: auto; }
#mindmap-pane { flex: 0 0 46%; overflow: hidden; border-left: 1px solid var(--border); background: var(--bg); }
body.view-reading #mindmap-pane { display: none; }
body.view-mindmap #reading-pane { display: none; }
body.view-mindmap #mindmap-pane { flex: 1 1 auto; border-left: 0; }
#mindmap-svg { display: block; width: 100%; height: 100%; }
#mindmap-pane .empty { position: absolute; inset: 0; }
#canvas-pane { flex: 1 1 auto; overflow: auto; display: none; }
#artifact-pane { flex: 1 1 auto; display: none; flex-direction: column; min-height: 0; }
body.mode-canvas #canvas-pane { display: block; }
body.mode-html #artifact-pane { display: flex; }
body.mode-canvas #reading-pane, body.mode-canvas #mindmap-pane,
body.mode-html #reading-pane, body.mode-html #mindmap-pane,
body.mode-html #canvas-pane { display: none !important; }
#artifact-frame { flex: 1 1 auto; width: 100%; border: 0; background: #ffffff; }
#artifact-source {
  flex: 1 1 auto; margin: 0; padding: 22px 26px; overflow: auto; white-space: pre-wrap;
  font-family: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
  font-size: 12.5px; line-height: 1.6; color: var(--fg); background: var(--bg);
}
.markdown-body { max-width: 980px; margin: 0 auto; padding: 32px 44px 140px; line-height: 1.78; font-size: 15.5px; }
.markdown-body > :first-child { margin-top: 0; }
.markdown-body h1, .markdown-body h2, .markdown-body h3,
.markdown-body h4, .markdown-body h5, .markdown-body h6 { line-height: 1.35; margin: 1.6em 0 .65em; font-weight: 650; }
.markdown-body h1 { font-size: 1.85em; letter-spacing: -.01em; }
.markdown-body h2 { font-size: 1.4em; padding-bottom: .3em; border-bottom: 1px solid var(--border); }
.markdown-body h3 { font-size: 1.16em; }
.markdown-body h4 { font-size: 1.02em; }
.markdown-body p { margin: .75em 0; }
.markdown-body a { color: var(--accent); text-decoration: none; }
.markdown-body a:hover { text-decoration: underline; }
.markdown-body ul, .markdown-body ol { margin: .7em 0; padding-left: 1.6em; }
.markdown-body li { margin: .28em 0; }
.markdown-body li > p { margin: .3em 0; }
.markdown-body strong { font-weight: 650; }
.markdown-body blockquote {
  margin: 1em 0; padding: .2em 1em; color: var(--fg-muted);
  border-left: 3px solid var(--border-strong); background: var(--bg-soft);
  border-radius: 0 8px 8px 0;
}
.markdown-body hr { border: 0; border-top: 1px solid var(--border); margin: 2em 0; }
.markdown-body img { max-width: 100%; border-radius: 10px; }
.markdown-body code {
  font-family: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
  font-size: .88em; background: var(--code-bg); border: 1px solid var(--border);
  border-radius: 6px; padding: .12em .38em;
}
.markdown-body pre {
  margin: 1em 0; padding: 14px 16px; overflow: auto;
  background: var(--bg-soft); border: 1px solid var(--border-strong); border-radius: 12px;
}
.markdown-body pre code { background: none; border: 0; padding: 0; font-size: 13px; }
.markdown-body .table-wrap { margin: 1.2em 0; border: 1px solid var(--border-strong); border-radius: 12px; overflow: auto; }
.markdown-body table { width: 100%; border-collapse: collapse; font-size: 14px; }
.markdown-body thead th {
  background: var(--table-head); text-align: left; font-weight: 650;
  padding: 11px 14px; border-bottom: 1px solid var(--border-strong); white-space: nowrap;
}
.markdown-body tbody td { padding: 10px 14px; border-bottom: 1px solid var(--border); vertical-align: top; }
.markdown-body tbody tr:last-child td { border-bottom: 0; }
.markdown-body tbody tr:nth-child(even) { background: var(--table-alt); }
.markdown-body tbody tr:hover { background: var(--accent-soft); }
.sec > h1, .sec > h2, .sec > h3, .sec > h4, .sec > h5, .sec > h6 { position: relative; padding-left: 17px; cursor: pointer; }
.sec > h1::before, .sec > h2::before, .sec > h3::before,
.sec > h4::before, .sec > h5::before, .sec > h6::before {
  content: "\25BE"; position: absolute; left: 0; top: 50%; transform: translateY(-50%);
  font-size: .62em; color: var(--fg-muted); opacity: .8; transition: transform .15s ease;
}
.sec.collapsed > h1::before, .sec.collapsed > h2::before, .sec.collapsed > h3::before,
.sec.collapsed > h4::before, .sec.collapsed > h5::before, .sec.collapsed > h6::before {
  transform: translateY(-50%) rotate(-90deg);
}
.sec-body { min-height: 0; }
.sec.collapsed > .sec-body { display: none; }
.mermaid-block {
  display: flex; justify-content: center; margin: 1.3em 0; padding: 16px;
  border: 1px solid var(--border); border-radius: 12px; background: var(--bg-soft); overflow: auto;
}
.mermaid-block svg { max-width: 100%; height: auto; }
.mermaid-hint { color: var(--fg-muted); font-size: 12.5px; }
.diagram-error { margin: 0; padding: 0; border: 0; background: none; color: var(--err); font-size: 12.5px; white-space: pre-wrap; }
.empty { display: flex; align-items: center; justify-content: center; height: 100%; padding: 40px; text-align: center; color: var(--fg-muted); font-size: 14px; }
#toast {
  position: fixed; left: 50%; bottom: 22px; transform: translateX(-50%);
  padding: 9px 15px; border-radius: 10px; font-size: 13px;
  background: var(--bg-elev); border: 1px solid var(--border-strong); box-shadow: var(--shadow);
  z-index: 90;
}

/* ---------- Visual Canvas ---------- */
#canvas-root { max-width: 1020px; margin: 0 auto; padding: 36px 40px 144px; }
.canvas-headline { margin: 0; font-size: 30px; font-weight: 700; line-height: 1.24; letter-spacing: -.02em; }
.canvas-deck { margin: 10px 0 0; font-size: 15px; line-height: 1.65; color: var(--fg-muted); max-width: 74ch; }
.badges { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }
.badge {
  font-size: 11.5px; font-weight: 550; padding: 3px 10px; border-radius: 999px;
  border: 1px solid var(--border-strong); background: var(--bg-soft); color: var(--fg-muted);
}
.badge[data-tone="ok"] { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 40%, transparent); background: color-mix(in srgb, var(--ok) 10%, transparent); }
.badge[data-tone="warn"] { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 40%, transparent); background: color-mix(in srgb, var(--warn) 10%, transparent); }
.badge[data-tone="err"] { color: var(--err); border-color: color-mix(in srgb, var(--err) 40%, transparent); background: color-mix(in srgb, var(--err) 10%, transparent); }
.badge[data-tone="accent"] { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 40%, transparent); background: var(--accent-soft); }
.canvas-toc {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
  margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--border);
}
.canvas-toc-pill {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 5px 12px; border-radius: 999px; font-size: 12px; font-weight: 550;
  color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border);
  cursor: pointer; transition: border-color .15s ease, color .15s ease, background-color .15s ease, transform .15s ease;
}
.canvas-toc-pill:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); transform: translateY(-1px); }
.canvas-toc-pill.active { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 50%, transparent); background: var(--accent-soft); font-weight: 600; }
.canvas-toc-num { font-size: 10.5px; font-weight: 700; font-variant-numeric: tabular-nums; opacity: .75; }
.cv-sections { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 28px; margin-top: 36px; }
.cv-section { grid-column: 1 / -1; min-width: 0; margin-top: 0; scroll-margin-top: 24px; }
.cv-section[data-span="1"] { grid-column: span 1; }
#stage[data-split] .cv-section[data-span="1"] { grid-column: 1 / -1; }
.cv-sec-title {
  display: flex; align-items: center; gap: 8px;
  font-size: 11.5px; font-weight: 650; letter-spacing: .08em; text-transform: uppercase;
  color: var(--fg-muted); margin-bottom: 14px;
}
.cv-sec-num {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 22px; height: 18px; padding: 0 5px; border-radius: 999px;
  font-size: 10px; font-weight: 700; letter-spacing: .02em; font-variant-numeric: tabular-nums;
  color: var(--accent); background: var(--accent-soft);
}
.raw-json {
  margin: 0; padding: 18px 20px; overflow: auto; white-space: pre-wrap;
  font-family: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
  font-size: 12.5px; line-height: 1.65; color: var(--fg);
  background: var(--bg-soft); border: 1px solid var(--border); border-radius: 12px;
}
.kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(168px, 1fr)); gap: 16px; }
.kpi { position: relative; padding: 16px; border: 1px solid var(--border); border-radius: 12px; background: var(--bg-elev); transition: border-color .15s ease, transform .15s ease, box-shadow .15s ease; }
.kpi:hover { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); transform: translateY(-1px); box-shadow: var(--shadow); }
.kpi-value { font-size: 30px; font-weight: 700; line-height: 1.15; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
.kpi-label { margin-top: 8px; font-size: 12px; color: var(--fg-muted); }
.kpi-note { margin-top: 4px; font-size: 11.5px; color: var(--fg-muted); opacity: .85; }
.kpi-dot { position: absolute; top: 16px; right: 16px; width: 8px; height: 8px; border-radius: 50%; background: var(--info); }
.kpi[data-status="ok"] .kpi-dot { background: var(--ok); box-shadow: 0 0 0 3px rgba(22, 163, 74, .14); }
.kpi[data-status="warn"] .kpi-dot { background: var(--warn); box-shadow: 0 0 0 3px rgba(217, 119, 6, .14); }
.kpi[data-status="err"] .kpi-dot { background: var(--err); box-shadow: 0 0 0 3px rgba(220, 38, 38, .14); }
.kpi[data-status="info"] .kpi-dot { background: var(--info); box-shadow: 0 0 0 3px var(--accent-soft); }

.graph-block { position: relative; }
.graph-tools { display: flex; align-items: center; justify-content: flex-end; gap: 4px; margin: 0 0 8px; }
.graph-tools button {
  font-size: 11.5px; line-height: 1; padding: 5px 9px; border-radius: 7px;
  background: var(--bg-soft); border: 1px solid var(--border-strong); color: var(--fg-muted);
}
.graph-tools button:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); }
.graph-zoom { min-width: 44px; text-align: center; font-size: 11.5px; font-variant-numeric: tabular-nums; color: var(--fg-muted); }
.graph-wrap { position: relative; border: 1px solid var(--border); border-radius: 16px; background: var(--bg-soft); overflow: auto; max-height: 72vh; }
.graph-scale-box { position: relative; }
.graph-inner { position: relative; transform-origin: 0 0; }
.graph-svg { position: absolute; left: 0; top: 0; z-index: 1; pointer-events: none; overflow: visible; }
.graph-svg .g-edge { fill: none; stroke: var(--fg-muted); stroke-opacity: .5; stroke-width: 1.6; transition: stroke .16s, opacity .16s, stroke-opacity .16s; }
.graph-svg .g-edge.hl { stroke: var(--accent); stroke-opacity: 1; stroke-width: 2.2; }
.graph-svg .g-edge.dim { opacity: .16; }
.graph-svg .g-arrow { fill: var(--fg-muted); fill-opacity: .65; }
.graph-labels { position: absolute; inset: 0; z-index: 3; pointer-events: none; }
.g-edge-pill {
  position: absolute; transform: translate(-50%, -50%);
  padding: 1px 8px; border-radius: 999px; white-space: nowrap;
  font-size: 10.5px; line-height: 15px; color: var(--fg-muted);
  background: var(--bg-elev); border: 1px solid var(--border-strong);
  box-shadow: 0 1px 2px rgba(15, 23, 42, .07);
  transition: color .16s, border-color .16s, opacity .16s;
}
.g-edge-pill.hl { color: var(--accent); border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.g-edge-pill.dim { opacity: .2; }
.g-node {
  position: absolute; z-index: 2; display: flex; flex-direction: column; justify-content: center; gap: 2px;
  padding: 8px 12px; border: 1px solid var(--border-strong); border-radius: 12px;
  background: var(--bg-elev); cursor: pointer; overflow: hidden;
  transition: border-color .16s, box-shadow .16s, opacity .16s;
}
.g-node:hover { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.g-node .g-label {
  font-size: 12.8px; font-weight: 620; line-height: 1.28;
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2;
  overflow: hidden; overflow-wrap: anywhere;
}
.g-node .g-tag { font-size: 10.5px; color: var(--fg-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.g-node .g-dot { position: absolute; right: 9px; top: 9px; width: 7px; height: 7px; border-radius: 50%; background: var(--info); }
.g-node[data-status="ok"] .g-dot { background: var(--ok); }
.g-node[data-status="warn"] .g-dot { background: var(--warn); }
.g-node[data-status="err"] .g-dot { background: var(--err); }
.g-node.hl { border-color: var(--accent); box-shadow: 0 0 0 2px var(--accent-soft); }
.g-node.dim { opacity: .26; }
.g-node:focus-visible, .bento-card:focus-visible, .step:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.graph-legend { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 10px; font-size: 11px; color: var(--fg-muted); }
.graph-legend span { display: inline-flex; align-items: center; gap: 5px; }
.graph-legend span::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--info); }
.graph-legend span[data-status="ok"]::before { background: var(--ok); }
.graph-legend span[data-status="warn"]::before { background: var(--warn); }
.graph-legend span[data-status="err"]::before { background: var(--err); }

.cmp-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(256px, 1fr)); gap: 16px; }
.cmp-card { display: flex; flex-direction: column; gap: 10px; padding: 16px; border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev); transition: border-color .15s ease, transform .15s ease, box-shadow .15s ease; }
.cmp-card:hover { border-color: color-mix(in srgb, var(--accent) 45%, var(--border)); transform: translateY(-1px); box-shadow: var(--shadow); }
.cmp-card[data-recommended="true"] { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent) inset; }
.cmp-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.cmp-name { font-size: 15px; font-weight: 660; }
.cmp-chip { font-size: 10.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; color: var(--accent); background: var(--accent-soft); border: 1px solid color-mix(in srgb, var(--accent) 35%, transparent); }
.cmp-score-row { display: grid; grid-template-columns: 64px 1fr 24px; align-items: center; gap: 8px; font-size: 11.5px; color: var(--fg-muted); }
.cmp-score-row b { font-weight: 600; color: var(--fg); text-align: right; font-variant-numeric: tabular-nums; }
.bar { height: 6px; border-radius: 999px; background: var(--bg-soft); border: 1px solid var(--border); overflow: hidden; }
.bar > i { display: block; height: 100%; background: var(--accent); border-radius: 999px; transition: width .3s ease; }
.cmp-card[data-recommended="true"] .bar > i { background: var(--ok); }
.cmp-list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; }
.cmp-list li { display: flex; gap: 6px; align-items: flex-start; line-height: 1.5; }
.cmp-list li::before { flex: 0 0 auto; font-weight: 700; }
.cmp-list.pros li::before { content: "\2713"; color: var(--ok); }
.cmp-list.cons li::before { content: "\2715"; color: var(--err); }
.cmp-summary { font-size: 12.5px; color: var(--fg-muted); line-height: 1.55; }
.cmp-foot { margin-top: auto; }
.ghost-btn { font-size: 12px; padding: 5px 11px; border-radius: 8px; background: transparent; border: 1px solid var(--border-strong); color: var(--fg-muted); }
.ghost-btn:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); }

.bento { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; }
.bento-card {
  grid-column: span var(--span, 1); display: flex; flex-direction: column; gap: 8px;
  padding: 16px; border: 1px solid var(--border); border-radius: 12px; background: var(--bg-elev);
  cursor: pointer; transition: border-color .15s ease, transform .15s ease, box-shadow .15s ease;
}
.bento-card:hover { border-color: var(--accent); transform: translateY(-1px); box-shadow: var(--shadow); }
.bento-card[data-tone="accent"] { border-color: color-mix(in srgb, var(--accent) 40%, var(--border)); background: linear-gradient(180deg, var(--accent-soft), transparent 60%), var(--bg-elev); }
.bento-card[data-tone="ok"] { border-color: color-mix(in srgb, var(--ok) 38%, var(--border)); }
.bento-card[data-tone="warn"] { border-color: color-mix(in srgb, var(--warn) 38%, var(--border)); }
.bento-card[data-tone="err"] { border-color: color-mix(in srgb, var(--err) 38%, var(--border)); }
.bc-tag { font-size: 10.5px; font-weight: 600; letter-spacing: .04em; text-transform: uppercase; color: var(--fg-muted); }
.bento-card[data-tone="accent"] .bc-tag { color: var(--accent); }
.bento-card[data-tone="ok"] .bc-tag { color: var(--ok); }
.bento-card[data-tone="warn"] .bc-tag { color: var(--warn); }
.bento-card[data-tone="err"] .bc-tag { color: var(--err); }
.bc-metric { font-size: 28px; font-weight: 700; letter-spacing: -.02em; line-height: 1.15; font-variant-numeric: tabular-nums; }
.bc-title { font-size: 14px; font-weight: 620; }
.bc-summary { font-size: 12.5px; color: var(--fg-muted); line-height: 1.55; }

.step-track { display: flex; align-items: stretch; border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev); padding: 16px; overflow-x: auto; }
.step { position: relative; flex: 1 0 128px; padding: 24px 16px 0 0; cursor: pointer; min-width: 0; }
.step .dot { position: absolute; top: 0; left: 0; width: 13px; height: 13px; border-radius: 50%; border: 2px solid var(--border-strong); background: var(--bg); z-index: 2; }
.step .line { position: absolute; top: 6px; left: 15px; right: 0; height: 2px; background: var(--border-strong); }
.step:last-child .line { display: none; }
.step[data-status="done"] .dot { background: var(--ok); border-color: var(--ok); }
.step[data-status="done"] .line { background: var(--ok); }
.step[data-status="active"] .dot { background: var(--accent); border-color: var(--accent); box-shadow: 0 0 0 4px var(--accent-soft); }
.step-num { font-size: 10.5px; font-weight: 650; color: var(--fg-muted); letter-spacing: .05em; }
.step-title { margin-top: 4px; font-size: 13.5px; font-weight: 620; line-height: 1.4; }
.step-summary { margin-top: 4px; font-size: 12px; color: var(--fg-muted); line-height: 1.5; }
.step[data-status="active"] .step-title { color: var(--accent); }

/* ---------- Explorer 交互探索器（Muse .loop-tabs 形态） ---------- */
.exp-box {
  border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev); overflow: hidden;
}
.exp-head {
  display: flex; flex-direction: column; gap: 10px;
  padding: 16px; border-bottom: 1px solid var(--border); background: var(--bg-soft);
}
.exp-sub { font-size: 12.5px; color: var(--fg-muted); line-height: 1.5; }
.exp-tabs { display: flex; flex-wrap: wrap; gap: 8px; }
.exp-tab {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 7px 14px; border-radius: 999px; font-size: 12.5px; font-weight: 560;
  color: var(--fg-muted); background: var(--bg-elev); border: 1px solid var(--border-strong);
  cursor: pointer; transition: border-color .15s ease, background-color .15s ease, color .15s ease, transform .12s ease;
}
.exp-tab:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); }
.exp-tab[aria-selected="true"] {
  color: var(--accent-fg); background: var(--accent); border-color: var(--accent); font-weight: 620;
}
.exp-tab-step { font-size: 10.5px; font-weight: 700; font-variant-numeric: tabular-nums; opacity: .78; }
.exp-tab-badge {
  font-size: 10px; font-weight: 650; padding: 1px 6px; border-radius: 999px;
  background: var(--bg-soft); color: var(--fg-muted); border: 1px solid var(--border);
}
.exp-tab[aria-selected="true"] .exp-tab-badge {
  background: color-mix(in srgb, var(--accent-fg) 20%, transparent); color: inherit; border-color: transparent;
}
.exp-panel {
  display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); gap: 24px;
  padding: 20px 24px; align-items: start;
}
.exp-panel:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.cv-sec-title:focus { outline: none; }
.cv-sec-title:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 6px; }
.exp-panel[data-layout="single"] { grid-template-columns: minmax(0, 1fr); }
.exp-main { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
.exp-title { margin: 0; font-size: 19px; font-weight: 660; line-height: 1.35; letter-spacing: -.01em; }
.exp-summary { margin: 0; font-size: 14px; line-height: 1.68; color: var(--fg-muted); }
.exp-points { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 8px; }
.exp-points li {
  position: relative; padding-left: 16px; font-size: 13.5px; line-height: 1.6; color: var(--fg);
}
.exp-points li::before {
  content: ""; position: absolute; left: 0; top: 9px; width: 6px; height: 6px;
  border-radius: 50%; background: var(--accent);
}
.exp-metrics { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 4px; }
.exp-metric {
  display: flex; flex-direction: column; gap: 2px; min-width: 108px;
  padding: 8px 12px; border-radius: 10px; background: var(--bg-soft); border: 1px solid var(--border);
}
.exp-metric-val { font-size: 17px; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.2; }
.exp-metric[data-status="ok"] .exp-metric-val { color: var(--ok); }
.exp-metric[data-status="warn"] .exp-metric-val { color: var(--warn); }
.exp-metric[data-status="err"] .exp-metric-val { color: var(--err); }
.exp-metric[data-status="accent"] .exp-metric-val { color: var(--accent); }
.exp-metric-lbl { font-size: 11px; color: var(--fg-muted); }
.exp-foot { display: flex; align-items: center; gap: 8px; margin-top: 4px; }
.exp-code-card {
  border: 1px solid var(--border-strong); border-radius: 12px; background: var(--code-bg);
  overflow: hidden; min-width: 0;
}
.exp-code-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 8px 12px; border-bottom: 1px solid var(--border); background: var(--bg-soft);
  font-size: 11px; font-weight: 600; letter-spacing: .04em; text-transform: uppercase; color: var(--fg-muted);
}
.exp-copy-btn {
  font-size: 11px; padding: 3px 8px; border-radius: 6px;
  background: var(--bg-elev); border: 1px solid var(--border-strong); color: var(--fg-muted);
  cursor: pointer; text-transform: none; letter-spacing: 0;
}
.exp-copy-btn:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); }
.exp-code-pre {
  margin: 0; padding: 14px 16px; overflow: auto; max-height: 320px;
  font-family: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
  font-size: 12.5px; line-height: 1.65; color: var(--fg); white-space: pre;
}
@media (max-width: 820px) {
  .exp-panel { grid-template-columns: minmax(0, 1fr); padding: 16px; gap: 16px; }
}
#stage[data-split] .exp-panel { grid-template-columns: minmax(0, 1fr); padding: 16px; gap: 16px; }

/* ---------- Visual 混合画布自由 HTML/SVG 区块 ---------- */
.vis-card {
  display: flex; flex-direction: column; gap: 12px;
  padding: 18px 20px; border: 1px solid var(--border); border-radius: 16px;
  background: var(--bg-elev); overflow: hidden;
}
.vis-card[data-bleed="true"] { padding: 0; gap: 0; }
.vis-caption { font-size: 12px; color: var(--fg-muted); line-height: 1.5; }
.vis-card[data-bleed="true"] .vis-caption { padding: 12px 16px 0; }
.vis-host { display: block; width: 100%; min-width: 0; }
.vis-iframe {
  display: block; width: 100%; border: 0; border-radius: 10px;
  background: transparent; min-height: 140px;
}
.vis-card[data-bleed="true"] .vis-iframe { border-radius: 0; }
.vis-foot { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.vis-card[data-bleed="true"] .vis-foot { padding: 10px 16px 14px; border-top: 1px solid var(--border); }
.exp-visual { min-width: 0; }
.exp-visual-full { grid-column: 1 / -1; min-width: 0; }
.exp-visual .vis-card, .exp-visual-full .vis-card { padding: 14px 16px; border-radius: 12px; background: var(--bg-soft); }

/* ---------- Bars 内联横向对比柱状条 ---------- */
.sr-only {
  position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px;
  overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; border: 0;
}
.bars-card {
  display: flex; flex-direction: column; gap: 14px;
  padding: 16px 20px; border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev);
  container-type: inline-size;
}
.bars-meta { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; font-size: 12px; color: var(--fg-muted); }
.bars-list { display: flex; flex-direction: column; gap: 12px; }
.bars-row {
  display: grid; grid-template-columns: minmax(140px, 210px) minmax(0, 1fr) 72px;
  align-items: center; gap: 12px; padding: 6px 8px; margin: 0 -8px; border-radius: 10px;
  transition: background-color .15s ease;
}
.bars-list[data-has-delta="true"] .bars-row {
  grid-template-columns: minmax(140px, 210px) minmax(0, 1fr) 136px;
}
.bars-row[data-drawer] { cursor: pointer; }
.bars-row[data-drawer]:hover { background: var(--accent-soft); }
.bars-lbl-wrap { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.bars-lbl { font-size: 13px; font-weight: 600; color: var(--fg); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bars-note { font-size: 11px; color: var(--fg-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bars-track {
  position: relative; height: 12px; border-radius: 999px;
  background: var(--bg-soft); border: 1px solid var(--border); overflow: visible;
}
.bars-fill {
  position: absolute; top: 0; bottom: 0; border-radius: 999px; background: var(--accent);
  transition: width .35s cubic-bezier(0.23, 1, 0.32, 1), left .35s cubic-bezier(0.23, 1, 0.32, 1);
}
.bars-row[data-tone="ok"] .bars-fill { background: var(--ok); }
.bars-row[data-tone="warn"] .bars-fill { background: var(--warn); }
.bars-row[data-tone="err"] .bars-fill { background: var(--err); }
.bars-row[data-tone="muted"] .bars-fill { background: var(--fg-muted); opacity: .55; }
.bars-zero-axis {
  position: absolute; top: -2px; bottom: -2px; width: 1.5px;
  background: var(--border-strong); pointer-events: none;
}
.bars-baseline {
  position: absolute; top: -4px; bottom: -4px; width: 2px;
  background: var(--fg-muted); opacity: .65; border-radius: 1px; pointer-events: none;
}
.bars-val-wrap { display: grid; grid-template-columns: 1fr; align-items: center; justify-items: end; gap: 6px; }
.bars-list[data-has-delta="true"] .bars-val-wrap { grid-template-columns: 1fr 60px; }
.bars-val { font-size: 13.5px; font-weight: 700; font-variant-numeric: tabular-nums; color: var(--fg); white-space: nowrap; }
.bars-delta {
  font-size: 11px; font-weight: 650; font-variant-numeric: tabular-nums;
  padding: 1px 7px; border-radius: 999px; text-align: center; white-space: nowrap;
  color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border);
}
.bars-delta-empty { display: inline-block; width: 1px; height: 1px; }
.bars-delta[data-sign="pos"] { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 40%, transparent); background: color-mix(in srgb, var(--ok) 10%, transparent); }
.bars-delta[data-sign="neg"] { color: var(--err); border-color: color-mix(in srgb, var(--err) 40%, transparent); background: color-mix(in srgb, var(--err) 10%, transparent); }
@container (max-width: 520px) {
  .bars-list .bars-row,
  .bars-list[data-has-delta="true"] .bars-row {
    grid-template-columns: minmax(0, 1fr) auto; gap: 6px 10px;
  }
  .bars-list[data-has-delta="true"] .bars-val-wrap { grid-template-columns: auto auto; }
  .bars-list .bars-track { grid-column: 1 / -1; order: 3; }
}
@media (max-width: 640px) {
  .bars-list .bars-row,
  .bars-list[data-has-delta="true"] .bars-row {
    grid-template-columns: minmax(0, 1fr) auto; gap: 6px 10px;
  }
  .bars-list[data-has-delta="true"] .bars-val-wrap { grid-template-columns: auto auto; }
  .bars-list .bars-track { grid-column: 1 / -1; order: 3; }
}

/* ---------- 科研表格 / 图表 / 长文 ---------- */
.tbl-card { border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev); overflow: hidden; }
.tbl-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 10px 12px; border-bottom: 1px solid var(--border); background: var(--bg-soft); }
.tbl-caption { flex: 1 1 150px; min-width: 0; font-size: 12px; color: var(--fg-muted); }
.tbl-tools { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-left: auto; }
.tbl-search {
  width: 138px; padding: 5px 9px; font-size: 12px; color: var(--fg);
  background: var(--bg-elev); border: 1px solid var(--border-strong); border-radius: 8px;
}
.tbl-search:focus { outline: 2px solid var(--accent-soft); border-color: var(--accent); }
.tbl-btn {
  font-size: 11.5px; line-height: 1; padding: 5px 9px; border-radius: 7px;
  background: var(--bg-elev); border: 1px solid var(--border-strong); color: var(--fg-muted);
  transition: transform 100ms cubic-bezier(0.23, 1, 0.32, 1), background-color 90ms ease, border-color 90ms ease, color 90ms ease;
}
.tbl-btn:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); }
.tbl-btn:active { transform: scale(0.97); }
.tbl-btn[aria-pressed="true"] { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 45%, transparent); background: var(--accent-soft); }
.tbl-filter-bar {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  padding: 7px 12px; border-bottom: 1px solid var(--border); background: var(--bg-elev);
}
.tbl-col-filter-bar { background: var(--bg-soft); padding: 6px 12px; }
.tbl-filter-label {
  font-size: 11px; font-weight: 600; color: var(--fg-muted);
  letter-spacing: 0.02em; margin-right: 2px; user-select: none;
}
.tbl-filter-sep { width: 1px; height: 14px; background: var(--border-strong); margin: 0 2px; }
.tbl-pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 4px 9px; border-radius: 999px; font-size: 11.5px; line-height: 1.2; font-weight: 500;
  color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border-strong);
  transition: transform 100ms cubic-bezier(0.23, 1, 0.32, 1), background-color 90ms ease, border-color 90ms ease, color 90ms ease;
}
.tbl-pill:hover { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); }
.tbl-pill:active { transform: scale(0.97); }
.tbl-pill[aria-pressed="true"] {
  color: var(--accent); font-weight: 600;
  border-color: color-mix(in srgb, var(--accent) 50%, transparent); background: var(--accent-soft);
}
.tbl-pill-count { font-size: 10.5px; opacity: .75; font-variant-numeric: tabular-nums; }
.tbl-pin-base { margin-left: auto; }
.tbl-pin-base:hover {
  color: var(--warn); border-color: var(--warn);
  background: color-mix(in srgb, var(--warn) 10%, transparent);
}
.tbl-pin-base[aria-pressed="true"] {
  color: var(--warn); font-weight: 600;
  border-color: color-mix(in srgb, var(--warn) 45%, transparent);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
}
@media (prefers-reduced-motion: reduce) {
  .tbl-pill, .tbl-btn { transition: none; }
  .tbl-pill:active, .tbl-btn:active { transform: none; }
}
.tbl-scroll { overflow: auto; max-height: 68vh; }
.exp-tbl { width: 100%; border-collapse: collapse; font-size: 12.8px; font-variant-numeric: tabular-nums; }
.exp-tbl thead th {
  position: sticky; top: 0; z-index: 2; padding: 9px 11px; white-space: nowrap;
  background: var(--table-head); border-bottom: 1px solid var(--border-strong);
  font-weight: 650; font-size: 11.5px; color: var(--fg-muted); cursor: pointer; user-select: none;
}
.exp-tbl thead th.tbl-act-head { cursor: default; width: 72px; }
.exp-tbl thead th:hover { color: var(--accent); }
.exp-tbl thead th.sorted { color: var(--accent); }
.exp-tbl thead th.tbl-group-th { text-align: center; cursor: default; background: var(--bg-soft); font-size: 10.5px; letter-spacing: .04em; }
.exp-tbl thead tr.tbl-group-row th { position: static; }
.tbl-unit { font-weight: 500; color: var(--fg-muted); font-size: 10.5px; }
.tbl-sort { margin-left: 3px; font-size: 10px; opacity: .85; }
.exp-tbl tbody td { position: relative; padding: 8px 11px; border-bottom: 1px solid var(--border); vertical-align: top; }
.exp-tbl tbody tr:last-child td { border-bottom: 0; }
.exp-tbl tbody tr:nth-child(even) { background: var(--table-alt); }
.exp-tbl tbody tr:hover { background: var(--accent-soft); }
.exp-tbl tbody tr[data-drawer] { cursor: pointer; }
.exp-tbl tbody tr.divider td { border-top: 1px solid var(--border-strong); }
.exp-tbl tbody tr.divider:first-child td { border-top: 0; }
.exp-tbl tbody tr.emph td { background: color-mix(in srgb, var(--accent) 7%, transparent); font-weight: 600; }
.exp-tbl tbody tr.is-base td { background: color-mix(in srgb, var(--warn) 9%, transparent); }
.tbl-act { width: 72px; white-space: nowrap; }
.tbl-base-btn {
  padding: 3px 7px; font-size: 10.5px; line-height: 1.2; border-radius: 6px;
  color: var(--fg-muted); background: transparent; border: 1px solid var(--border-strong);
  opacity: .32; transition: opacity .15s, color .15s, border-color .15s;
}
.exp-tbl tbody tr:hover .tbl-base-btn { opacity: 1; }
.tbl-base-btn:hover { color: var(--warn); border-color: var(--warn); background: color-mix(in srgb, var(--warn) 10%, transparent); }
.tbl-base-tag { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 10.5px; font-weight: 600; color: var(--warn); background: color-mix(in srgb, var(--warn) 12%, transparent); border: 1px solid color-mix(in srgb, var(--warn) 38%, transparent); }
.tbl-best { font-weight: 700; color: var(--ok); }
.tbl-second { font-weight: 600; text-decoration: underline; text-underline-offset: 2px; color: var(--fg); }
.tbl-delta { display: block; margin-top: 2px; font-size: 10.5px; line-height: 1.2; font-variant-numeric: tabular-nums; }
.tbl-delta[data-tone="pos"] { color: var(--ok); }
.tbl-delta[data-tone="neg"] { color: var(--err); }
.tbl-delta[data-tone="zero"] { color: var(--fg-muted); }
.tbl-cell-note { border-bottom: 1px dotted var(--fg-muted); cursor: help; border-radius: 2px; }
.tbl-cell-note:hover, .tbl-cell-note:focus-visible { border-bottom-color: var(--accent); }
.tbl-cell-note:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.tbl-tip {
  position: fixed; z-index: 40; max-width: min(320px, calc(100vw - 24px));
  padding: 7px 10px; border-radius: 7px;
  font-size: 11.5px; line-height: 1.45; font-weight: 400; text-align: left;
  white-space: normal; word-break: break-word; overflow-wrap: anywhere;
  pointer-events: none;
  color: var(--fg); background: var(--bg-elev); border: 1px solid var(--border-strong);
  box-shadow: var(--shadow);
}
.tbl-meter { height: 4px; margin-top: 4px; border-radius: 999px; background: var(--border); overflow: hidden; min-width: 46px; }
.tbl-meter > i { display: block; height: 100%; border-radius: 999px; background: linear-gradient(90deg, var(--accent), var(--ok)); }
.tbl-sub { margin-top: 2px; font-size: 10px; line-height: 1.25; color: var(--fg-muted); }
.tbl-note { padding: 9px 12px; border-top: 1px solid var(--border); font-size: 11.5px; color: var(--fg-muted); line-height: 1.55; }
.tbl-empty { padding: 26px 12px; text-align: center; color: var(--fg-muted); font-size: 12.5px; }
.tbl-export-box { border-top: 1px solid var(--border); background: var(--bg-soft); }
.tbl-export-head { display: flex; align-items: center; gap: 8px; padding: 8px 12px 0; font-size: 11px; font-weight: 650; letter-spacing: .05em; text-transform: uppercase; color: var(--fg-muted); }
.tbl-export-close { margin-left: auto; padding: 2px 7px; font-size: 11px; border-radius: 6px; }
.tbl-export-preview {
  margin: 8px 12px 12px; padding: 10px 12px; max-height: 220px; overflow: auto;
  white-space: pre; font-family: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
  font-size: 11.5px; line-height: 1.55; color: var(--fg);
  background: var(--bg-elev); border: 1px solid var(--border); border-radius: 9px;
}

.chart-card { border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev); padding: 12px 12px 8px; }
.chart-stage { position: relative; }
.chart-svg-host { min-height: 120px; }
.chart-svg { display: block; width: 100%; height: auto; overflow: visible; }
.chart-grid { stroke: var(--border); stroke-width: 1; }
.chart-tick { fill: var(--fg-muted); font-size: 10.5px; font-variant-numeric: tabular-nums; }
.chart-axis-label { fill: var(--fg-muted); font-size: 11px; font-weight: 550; }
.chart-ref { stroke: var(--warn); stroke-width: 1.3; stroke-dasharray: 5 4; opacity: .8; }
.chart-ref-label { fill: var(--warn); font-size: 10.5px; }
.chart-bar { transition: opacity .15s; }
.chart-bar:hover { opacity: .82; }
.chart-line { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
.chart-line.dashed { stroke-dasharray: 6 4; }
.chart-point { stroke: var(--bg); stroke-width: 1.4; }
.chart-point:hover { stroke: var(--accent); stroke-width: 2; }
.chart-pareto { fill: none; stroke: var(--accent); stroke-width: 1.4; stroke-dasharray: 7 4; opacity: .7; }
.chart-point-label { fill: var(--fg-muted); font-size: 10px; pointer-events: none; }
.chart-cell { stroke: var(--bg); stroke-width: 1; }
.chart-cell[data-tone="good"] { fill: var(--ok); }
.chart-cell[data-tone="bad"] { fill: var(--err); }
.chart-cell[data-tone="strong"] { fill: var(--accent); }
.chart-cell[data-tone="mid"] { fill: var(--accent); }
.chart-cell-text { fill: var(--fg); font-size: 10.5px; font-variant-numeric: tabular-nums; pointer-events: none; }
.chart-tip {
  position: absolute; z-index: 5; max-width: 240px; padding: 5px 8px; border-radius: 7px;
  font-size: 11px; line-height: 1.45; white-space: nowrap; pointer-events: none;
  color: var(--fg); background: var(--bg-elev); border: 1px solid var(--border-strong);
  box-shadow: var(--shadow);
}
.chart-legend { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; padding: 8px 2px 4px; min-height: 28px; }
.chart-pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px; border-radius: 999px;
  font-size: 11px; color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border-strong);
}
.chart-pill:hover { color: var(--accent); border-color: var(--accent); }
.chart-pill[data-hidden="true"] { opacity: .45; text-decoration: line-through; }
.chart-pill i { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }
.chart-scale-label { font-size: 11px; color: var(--fg-muted); font-variant-numeric: tabular-nums; }
.chart-note { padding: 2px 2px 4px; font-size: 11.5px; color: var(--fg-muted); line-height: 1.55; }

.prose-card.markdown-body {
  max-width: none; margin: 0; padding: 18px 20px; font-size: 14px; line-height: 1.72;
  border: 1px solid var(--border); border-radius: 16px; background: var(--bg-elev);
}
.prose-card.markdown-body > :first-child { margin-top: 0; }
.prose-card.markdown-body > :last-child { margin-bottom: 0; }
.prose-card[data-tone="ok"] { border-color: color-mix(in srgb, var(--ok) 38%, var(--border)); }
.prose-card[data-tone="warn"] { border-color: color-mix(in srgb, var(--warn) 38%, var(--border)); }
.prose-card[data-tone="err"] { border-color: color-mix(in srgb, var(--err) 38%, var(--border)); }
.prose-card[data-tone="accent"] { border-color: color-mix(in srgb, var(--accent) 40%, var(--border)); }
@media (max-width: 960px) {
  .cv-sections { grid-template-columns: minmax(0, 1fr); }
  .cv-section[data-span="1"] { grid-column: 1 / -1; }
  .tbl-search { width: 112px; }
}

/* ---------- Inspector 抽屉（悬浮滑出，不挤压主画布） ---------- */
#drawer-backdrop {
  position: fixed; inset: 0; z-index: 55;
  background: rgba(15, 23, 42, .16);
  opacity: 0; pointer-events: none;
  transition: opacity .22s ease;
}
html[data-theme="dark"] #drawer-backdrop { background: rgba(0, 0, 0, .44); }
body.drawer-open #drawer-backdrop { opacity: 1; pointer-events: auto; }
#drawer {
  position: fixed; top: 10px; right: 10px; bottom: 10px; width: min(448px, calc(100vw - 20px));
  display: flex; flex-direction: column; z-index: 60;
  background: var(--bg-elev); border: 1px solid var(--border-strong); border-radius: 16px;
  box-shadow: 0 20px 56px rgba(15, 23, 42, .20);
  transform: translateX(calc(100% + 24px)); transition: transform .24s cubic-bezier(.22, .61, .36, 1);
}
html[data-theme="dark"] #drawer { box-shadow: 0 20px 60px rgba(0, 0, 0, .62); }
#drawer.open { transform: none; }
.drawer-head { display: flex; align-items: flex-start; gap: 10px; padding: 16px 18px 14px; border-bottom: 1px solid var(--border); }
.drawer-head-main { min-width: 0; flex: 1 1 auto; }
.drawer-kicker { font-size: 10.5px; font-weight: 650; letter-spacing: .08em; text-transform: uppercase; color: var(--accent); }
.drawer-title { margin-top: 4px; font-size: 16px; font-weight: 670; line-height: 1.4; word-break: break-word; }
.drawer-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.drawer-close { flex: 0 0 auto; width: 30px; height: 30px; padding: 0; font-size: 17px; line-height: 1; border-radius: 8px; background: var(--bg-soft); border-color: var(--border); }
.drawer-body { flex: 1 1 auto; overflow: auto; padding: 18px; }
.drawer-summary { font-size: 13px; color: var(--fg-muted); line-height: 1.6; padding: 10px 12px; border-radius: 10px; background: var(--bg-soft); border: 1px solid var(--border); }
.drawer-body .markdown-body { max-width: none; padding: 0; font-size: 13.6px; line-height: 1.72; }
.drawer-files { margin-top: 16px; }
.drawer-files-title { font-size: 10.5px; font-weight: 650; letter-spacing: .07em; text-transform: uppercase; color: var(--fg-muted); margin-bottom: 7px; }
.file-chip {
  display: inline-block; margin: 0 6px 6px 0; padding: 4px 8px; border-radius: 7px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11.5px;
  background: var(--code-bg); border: 1px solid var(--border); color: var(--fg-muted);
  word-break: break-all;
}
.drawer-foot { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 18px; border-top: 1px solid var(--border); font-size: 11.5px; color: var(--fg-muted); }
@media (max-width: 900px) {
  .crumb-proj, .crumb-sep, .doc-sub { display: none; }
  .markdown-body { padding: 22px 20px 100px; font-size: 15px; }
  .pane-set.view-split .pane-frame { flex-direction: column; }
  .pane-set.view-split .pane[data-pane-role="mindmap"] { flex: 0 0 45%; border-left: 0; border-top: 1px solid var(--border); }
  #canvas-root { padding: 24px 18px 120px; }
  .bento { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .bento-card { grid-column: span 1; }
}
/* ---------- v4 Workbench：极简 260px 会话栏 / 分屏 / 阅读守卫 ---------- */
#shell { position: relative; flex: 1 1 auto; display: flex; min-height: 0; min-width: 0; overflow: hidden; }
#session-rail {
  flex: 0 0 260px; display: flex; flex-direction: column; min-height: 0; min-width: 0;
  overflow: hidden; opacity: 1;
  background: var(--rail-bg); border-right: 1px solid var(--border);
  transition: flex-basis .2s cubic-bezier(.22, .61, .36, 1), opacity .16s ease, border-color .16s ease;
}
#session-rail[data-open="false"] { flex-basis: 0; min-width: 0; overflow: hidden; opacity: 0; border-right: 0; pointer-events: none; }
html[data-rail-init="closed"] #session-rail { flex-basis: 0; min-width: 0; overflow: hidden; opacity: 0; border-right: 0; pointer-events: none; }
html.vr-booting #session-rail,
html.vr-booting #rail-reopen,
html.vr-booting #rail-backdrop { transition: none !important; }
.rail-inner {
  width: var(--rail-w, 260px); min-width: var(--rail-w, 260px);
  height: 100%; display: flex; flex-direction: column; min-height: 0;
}
.rail-head {
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  padding: 10px 10px 6px 12px;
}
.rail-title { font-size: 11px; font-weight: 650; letter-spacing: .06em; text-transform: uppercase; color: var(--fg-muted); min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rail-subbar {
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  padding: 0 10px 8px 10px;
}
.rail-tabs { display: flex; gap: 2px; padding: 2px; background: var(--bg-soft); border: 1px solid var(--border); border-radius: 8px; }
.rail-tabs button { border: 0; background: transparent; color: var(--fg-muted); padding: 2px 7px; font-size: 11px; border-radius: 6px; }
.rail-tabs button[data-active="true"] { background: var(--bg-elev); color: var(--fg); box-shadow: 0 1px 2px rgba(0, 0, 0, .08); }
.rail-fold-btn {
  flex: 0 0 auto; display: inline-flex; align-items: center; gap: 4px;
  height: 24px; padding: 0 7px; border-radius: 7px;
  border: 1px solid var(--border); background: var(--bg-soft);
  color: var(--fg-muted); font-size: 11px; font-weight: 550; line-height: 1;
  white-space: nowrap;
  transition: color .15s, background .15s, border-color .15s, transform .12s;
}
.rail-fold-btn:hover {
  color: var(--fg);
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border-strong));
  background: var(--accent-soft);
}
.rail-fold-btn:active { transform: scale(.96); }
.rail-fold-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rail-fold-btn[data-action="collapse"] .rail-fold-ico-expand { display: none; }
.rail-fold-btn[data-action="expand"] .rail-fold-ico-collapse { display: none; }
.rail-head-end { display: flex; align-items: center; gap: 4px; min-width: 0; }
.rail-close {
  flex: 0 0 auto; width: 26px; height: 26px; padding: 0;
  display: inline-flex; align-items: center; justify-content: center;
  border: 1px solid transparent; border-radius: 6px; color: var(--fg-muted); background: transparent; opacity: .78;
  transition: opacity .15s, color .15s, background .15s, border-color .15s, transform .12s;
}
.rail-close:hover { opacity: 1; color: var(--fg); background: var(--bg-soft); border-color: var(--border); }
#rail-toggle { position: relative; }
#rail-toggle[data-active="true"] { color: var(--fg); }
#rail-toggle[data-active="true"] .rail-ico-expand { display: none; }
#rail-toggle[data-active="false"] {
  background: var(--bg-soft); border-color: var(--border-strong); color: var(--fg);
}
#rail-toggle[data-active="false"] .rail-ico-collapse { display: none; }
#rail-toggle[data-active="false"]:hover {
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border-strong));
  color: var(--accent);
}
#rail-toggle:active, .rail-close:active { transform: scale(.96); }
.rail-toggle-dot {
  position: absolute; top: 5px; right: 5px; width: 6px; height: 6px;
  border-radius: 50%; background: var(--err); box-shadow: 0 0 0 2px var(--bg);
  pointer-events: none;
}
#rail-reopen {
  position: absolute; left: 0; top: 50%; transform: translateY(-50%); z-index: 20;
  display: inline-flex; align-items: center; justify-content: center;
  width: 18px; height: 44px; padding: 0;
  border: 1px solid var(--border-strong); border-left: 0; border-radius: 0 9px 9px 0;
  background: var(--bg-elev); color: var(--fg-muted);
  box-shadow: 2px 2px 10px rgba(15, 23, 42, .08);
  transition: width .15s ease, color .15s ease, background .15s ease, border-color .15s ease, transform .12s ease;
}
html[data-theme="dark"] #rail-reopen { box-shadow: 2px 2px 12px rgba(0, 0, 0, .42); }
#rail-reopen:hover, #rail-reopen:focus-visible {
  width: 24px; color: var(--accent); background: var(--bg-soft);
  border-color: color-mix(in srgb, var(--accent) 45%, var(--border-strong));
}
#rail-reopen:active { transform: translateY(-50%) scale(.96); }
.rail-list { flex: 1 1 auto; overflow: auto; padding: 4px 8px 16px; display: flex; flex-direction: column; gap: 4px; }
.rail-empty { padding: 26px 12px; text-align: center; font-size: 12px; color: var(--fg-muted); line-height: 1.6; }
.rail-card {
  position: relative; display: flex; align-items: flex-start; gap: 4px; padding: 7px 8px;
  border: 1px solid transparent; border-radius: 9px; background: transparent;
  cursor: pointer; transition: background .14s ease, border-color .14s ease;
}
.rail-card:hover { background: color-mix(in srgb, var(--fg) 4%, transparent); }
.rail-card[data-active="true"] {
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 24%, transparent);
}
.rail-card:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rail-accent { display: none; }
.rail-caret {
  flex: 0 0 auto; width: 16px; height: 18px; padding: 0; margin-top: 1px;
  border: 0; background: transparent; color: var(--fg-muted);
  font-size: 9px; line-height: 18px; text-align: center; border-radius: 4px;
  opacity: .35; transition: opacity .14s ease, background .14s ease, color .14s ease;
}
.rail-card:hover .rail-caret, .rail-card[aria-expanded="true"] .rail-caret, .rail-card[data-active="true"] .rail-caret { opacity: .9; }
.rail-caret:hover { color: var(--accent); background: var(--accent-soft); border-color: transparent; }
.rail-main { min-width: 0; flex: 1 1 auto; padding-right: 20px; transition: padding-right .12s ease; }
.rail-card:hover .rail-main, .rail-card:focus-within .rail-main,
.rail-board:hover .rail-board-main, .rail-board:focus-within .rail-board-main { padding-right: 76px; }
.rail-top { display: flex; align-items: center; gap: 5px; }
.rail-label { font-size: 12.5px; font-weight: 560; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rail-card[data-active="true"] .rail-label { font-weight: 650; color: var(--fg); }
.rail-client { display: none; }
.rail-sub { margin-top: 2px; font-size: 11px; color: var(--fg-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; opacity: .88; }
.rail-meta { display: none; }
.rail-unread {
  position: absolute; top: 8px; right: 8px; min-width: 15px; height: 15px; padding: 0 4px;
  border-radius: 999px; background: var(--accent); color: var(--accent-fg); font-size: 9.5px; font-weight: 650;
  line-height: 15px; text-align: center; transition: opacity .12s ease;
}
.rail-card:hover .rail-unread, .rail-card:focus-within .rail-unread { opacity: 0; pointer-events: none; }
.rail-actions {
  position: absolute; right: 6px; top: 50%; transform: translateY(-50%);
  display: flex; gap: 2px; padding: 2px; border-radius: 7px;
  background: var(--bg-elev); border: 1px solid var(--border); box-shadow: var(--shadow);
  opacity: 0; pointer-events: none; transition: opacity .12s ease;
}
.rail-card:hover .rail-actions, .rail-card:focus-within .rail-actions,
.rail-board:hover .rail-actions, .rail-board:focus-within .rail-actions { opacity: 1; pointer-events: auto; }
.rail-actions button { padding: 1px 6px; font-size: 10.5px; line-height: 1.45; border: 0; border-radius: 5px; background: transparent; color: var(--fg-muted); }
.rail-actions button:hover { background: var(--accent-soft); color: var(--accent); }
.rail-board {
  position: relative; display: flex; align-items: flex-start; gap: 6px;
  padding: 7px 8px 7px 10px; border: 1px solid transparent; border-radius: 9px;
  background: transparent; cursor: pointer; transition: border-color .14s, background .14s;
}
.rail-board:hover { background: color-mix(in srgb, var(--fg) 4%, transparent); }
.rail-board[data-active="true"] {
  border-color: color-mix(in srgb, var(--accent) 26%, transparent); background: var(--accent-soft);
}
.rail-board:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.rail-board-dot { flex: 0 0 auto; width: 7px; height: 7px; margin-top: 5px; border-radius: 50%; background: var(--fg-muted); }
.rail-board-dot[data-health="live"] { background: var(--ok); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 18%, transparent); }
.rail-board-dot[data-health="stale"] { background: var(--warn); }
.rail-board-dot[data-health="dead"], .rail-board-dot[data-health="err"] { background: var(--err); }
.rail-board-dot[data-health="complete"] { background: var(--accent); }
.rail-board-icon { flex: 0 0 auto; font-size: 11px; line-height: 1.5; }
.rail-board-main { min-width: 0; flex: 1 1 auto; padding-right: 22px; }
.rail-board-line { display: flex; align-items: center; gap: 5px; min-width: 0; }
.rail-board-title { flex: 1 1 auto; min-width: 0; font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rail-board-pill {
  flex: 0 0 auto; padding: 0 5px; border-radius: 999px; font-size: 9px; font-weight: 650;
  line-height: 14px; color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border);
}
.rail-board-pill[data-health="live"] { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 45%, transparent); background: color-mix(in srgb, var(--ok) 10%, transparent); }
.rail-board-pill[data-health="stale"] { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 45%, transparent); background: color-mix(in srgb, var(--warn) 10%, transparent); }
.rail-board-pill[data-health="dead"], .rail-board-pill[data-health="err"] { color: var(--err); border-color: color-mix(in srgb, var(--err) 45%, transparent); background: color-mix(in srgb, var(--err) 10%, transparent); }
.rail-board-pill[data-health="complete"] { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 45%, transparent); background: var(--accent-soft); }
.rail-board-meta { margin-top: 2px; font-size: 10px; color: var(--fg-muted); opacity: .9; }
.rail-board .rail-actions { opacity: 0; pointer-events: none; }
.rail-board:hover .rail-actions, .rail-board:focus-within .rail-actions { opacity: 1; pointer-events: auto; }
.board-status-pill {
  display: inline-block; margin-right: 2px; padding: 0 6px; border-radius: 999px;
  font-size: 9.5px; font-weight: 700; letter-spacing: .04em; line-height: 15px;
  color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border-strong);
}
.board-status-pill[data-health="live"] { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 45%, transparent); background: color-mix(in srgb, var(--ok) 10%, transparent); }
.board-status-pill[data-health="stale"] { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 45%, transparent); background: color-mix(in srgb, var(--warn) 10%, transparent); }
.board-status-pill[data-health="dead"], .board-status-pill[data-health="err"] { color: var(--err); border-color: color-mix(in srgb, var(--err) 45%, transparent); background: color-mix(in srgb, var(--err) 10%, transparent); }
.board-status-pill[data-health="complete"] { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 45%, transparent); background: var(--accent-soft); }
.board-status-meta { opacity: .9; }
.rail-project-pill {
  flex: 0 1 auto; max-width: 88px; padding: 0 6px;
  font-size: 9.5px; font-weight: 600; line-height: 15px; color: var(--fg-muted);
  background: var(--bg-elev); border: 1px solid var(--border); border-radius: 999px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.rail-group { display: flex; flex-direction: column; gap: 2px; }
.rail-group + .rail-group { margin-top: 2px; }
.rail-group-head {
  display: flex; align-items: center; gap: 6px; width: 100%;
  padding: 5px 7px; border: 0; background: transparent; border-radius: 8px;
  color: var(--fg-muted); text-align: left; font-size: 11px; font-weight: 650;
  letter-spacing: .02em; cursor: pointer;
}
.rail-group-head:hover { color: var(--fg); background: var(--bg-soft); border-color: transparent; }
.rail-group-head:focus-visible { outline: 2px solid var(--accent); outline-offset: 0; }
.rail-chevron { flex: 0 0 auto; width: 12px; font-size: 9px; text-align: center; opacity: .85; }
.rail-proj-dot { flex: 0 0 auto; width: 8px; height: 8px; border-radius: 50%; background: var(--accent); }
.rail-group-label { flex: 1 1 auto; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rail-group-pinned .rail-group-label { color: var(--warn); }
.rail-group-count {
  flex: 0 0 auto; padding: 0 6px; font-size: 10px; font-weight: 600;
  color: var(--fg-muted); background: var(--bg-soft); border: 1px solid var(--border);
  border-radius: 999px; line-height: 15px;
}
.rail-group-unread {
  flex: 0 0 auto; min-width: 15px; height: 15px; padding: 0 4px;
  border-radius: 999px; background: var(--err); color: #fff;
  font-size: 9.5px; font-weight: 650; line-height: 15px; text-align: center;
}
.rail-group-body {
  display: flex; flex-direction: column; gap: 5px;
  margin-left: 12px; padding-left: 9px; border-left: 1px solid var(--border);
}
.rail-node { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.rail-replies {
  display: flex; flex-direction: column; gap: 2px;
  margin: 1px 0 3px 20px; padding: 3px 0 3px 9px;
  border-left: 2px solid var(--border-strong);
}
.rail-reply {
  position: relative; display: flex; align-items: center; gap: 6px; min-width: 0;
  padding: 4px 6px 4px 7px; border: 1px solid transparent; border-radius: 7px;
  cursor: pointer; transition: background .15s, border-color .15s;
}
.rail-reply:hover { background: var(--bg-soft); border-color: var(--border); }
.rail-reply[data-active="true"] {
  background: var(--accent-soft);
  border-color: color-mix(in srgb, var(--accent) 35%, transparent);
}
.rail-reply:focus-visible { outline: 2px solid var(--accent); outline-offset: 0; }
.rail-reply-num { flex: 0 0 auto; font-size: 10px; font-variant-numeric: tabular-nums; color: var(--fg-muted); }
.rail-reply-main { min-width: 0; flex: 1 1 auto; display: flex; flex-direction: column; gap: 1px; }
.rail-reply-line { display: flex; align-items: center; gap: 4px; min-width: 0; }
.rail-reply-title { flex: 1 1 auto; min-width: 0; font-size: 11.5px; font-weight: 550; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rail-reply-tag {
  flex: 0 0 auto; padding: 0 4px; border-radius: 4px;
  font-size: 9px; font-weight: 600; line-height: 14px;
  color: var(--fg-muted); background: transparent; opacity: .68;
}
.rail-reply-meta { font-size: 9.5px; color: var(--fg-muted); opacity: .85; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.rail-reply-unread { flex: 0 0 auto; width: 5px; height: 5px; border-radius: 50%; background: var(--err); }
.rail-reply-hint { padding: 4px 7px; font-size: 10.5px; color: var(--fg-muted); opacity: .8; }
.rail-foot { padding: 8px 10px; border-top: 1px solid var(--border); }
.rail-foot button { width: 100%; }
.feed-item {
  display: flex; gap: 8px; align-items: flex-start; padding: 8px 10px;
  border: 1px solid var(--border); border-radius: 10px; background: var(--bg-soft); cursor: pointer;
}
.feed-item:hover { border-color: var(--accent); }
.feed-seq { flex: 0 0 auto; font-size: 10.5px; font-variant-numeric: tabular-nums; color: var(--fg-muted); padding-top: 1px; }
.feed-main { min-width: 0; flex: 1 1 auto; }
.feed-title { font-size: 12px; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.feed-sub { margin-top: 2px; font-size: 10.5px; color: var(--fg-muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#new-reply-banner {
  display: flex; align-items: center; gap: 10px; padding: 7px 16px;
  background: var(--accent-soft); border-bottom: 1px solid var(--border); font-size: 12.5px; z-index: 9;
}
#new-reply-banner .spacer { flex: 1 1 auto; }
#new-reply-banner button { padding: 3px 10px; border-radius: 7px; }
#toast .toast-action { margin-left: 9px; padding: 2px 9px; border-radius: 6px; border-color: var(--accent); color: var(--accent); }
#stage { min-width: 0; }
#stage[data-split="h"] #pane-primary { flex: 1 1 50%; }
#stage[data-split="h"] #pane-secondary { flex: 1 1 50%; border-left: 1px solid var(--border-strong); }
#stage[data-split="v"] { flex-direction: column; }
#stage[data-split="v"] #pane-primary { flex: 1 1 50%; }
#stage[data-split="v"] #pane-secondary { flex: 1 1 50%; border-top: 1px solid var(--border-strong); }
.pane-set { display: flex; flex-direction: column; min-width: 0; min-height: 0; flex: 1 1 100%; }
.pane-frame { flex: 1 1 auto; display: flex; min-height: 0; min-width: 0; }
.pane-bar { display: flex; align-items: center; gap: 8px; padding: 5px 10px; border-bottom: 1px solid var(--border); background: var(--bg-elev); }
.pane-bar .doc { max-width: 42%; }
.pane-bar select { max-width: 190px; }
.pane-set .pane[data-pane-role="reading"] { flex: 1 1 auto; overflow: auto; }
.pane-set .pane[data-pane-role="mindmap"] { flex: 0 0 46%; overflow: hidden; border-left: 1px solid var(--border); background: var(--bg); }
.pane-set .pane[data-pane-role="canvas"] { flex: 1 1 auto; overflow: auto; display: none; }
.pane-set .pane[data-pane-role="artifact"] { flex: 1 1 auto; display: none; flex-direction: column; min-height: 0; }
.pane-set.mode-canvas .pane[data-pane-role="canvas"] { display: block; }
.pane-set.mode-html .pane[data-pane-role="artifact"] { display: flex; }
.pane-set.view-reading .pane[data-pane-role="mindmap"] { display: none; }
.pane-set.view-mindmap .pane[data-pane-role="reading"] { display: none; }
.pane-set.view-mindmap .pane[data-pane-role="mindmap"] { flex: 1 1 auto; border-left: 0; }
.pane-set.mode-canvas .pane[data-pane-role="reading"],
.pane-set.mode-canvas .pane[data-pane-role="mindmap"],
.pane-set.mode-html .pane[data-pane-role="reading"],
.pane-set.mode-html .pane[data-pane-role="mindmap"],
.pane-set.mode-html .pane[data-pane-role="canvas"] { display: none !important; }
.pane-canvas-root { max-width: 1020px; margin: 0 auto; padding: 36px 40px 128px; }
.pane-artifact-frame { flex: 1 1 auto; width: 100%; border: 0; background: #ffffff; }
.pane-artifact-source {
  flex: 1 1 auto; margin: 0; padding: 22px 26px; overflow: auto; white-space: pre-wrap;
  font-family: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
  font-size: 12.5px; line-height: 1.6; color: var(--fg); background: var(--bg);
}
.pane-mindmap-svg { display: block; width: 100%; height: 100%; }
#pane-secondary .markdown-body { padding: 24px 30px 120px; }
@media (max-width: 900px) {
  :root { --rail-w: min(280px, 84vw); }
  #session-rail {
    position: absolute; top: 0; left: 0; bottom: 0; z-index: 38;
    width: var(--rail-w); flex: none;
    box-shadow: 8px 0 28px rgba(15, 23, 42, .18);
    transform: translateX(0);
    transition: transform .22s cubic-bezier(.22, .61, .36, 1), opacity .16s ease;
  }
  html[data-theme="dark"] #session-rail { box-shadow: 8px 0 32px rgba(0, 0, 0, .55); }
  #session-rail[data-open="false"],
  html[data-rail-init="closed"] #session-rail {
    flex-basis: auto; transform: translateX(-100%); opacity: 0;
    box-shadow: none; pointer-events: none;
  }
  #rail-backdrop {
    position: absolute; inset: 0; z-index: 35;
    background: rgba(15, 23, 42, .22);
  }
  html[data-theme="dark"] #rail-backdrop { background: rgba(0, 0, 0, .48); }
  #rail-reopen { display: none !important; }
  .pane-bar .doc { display: none; }
  #stage[data-split="h"] { flex-direction: column; }
  #stage[data-split="h"] #pane-secondary { border-left: 0; border-top: 1px solid var(--border-strong); }
  .pane-canvas-root { padding: 20px 16px 110px; }
}
@media (prefers-reduced-motion: reduce) {
  #session-rail, #rail-reopen, #rail-toggle, .rail-close { transition: none; }
  .rail-fold-btn { transition: none; }
  #rail-toggle:active, .rail-close:active, .rail-fold-btn:active { transform: none; }
  #rail-reopen:active { transform: translateY(-50%); }
}
</style>
<script>
(function () {
  var root = document.documentElement;
  root.classList.add('vr-booting');
  var saved = null;
  try { saved = localStorage.getItem('vr.rail'); } catch (e) {}
  var compact = !!(window.matchMedia && window.matchMedia('(max-width: 900px)').matches);
  if (saved === '0' || compact) root.dataset.railInit = 'closed';
})();
</script>
</head>
<body class="mode-md view-reading">
<header id="topbar">
  <button type="button" id="rail-toggle" class="icon-btn" aria-controls="session-rail" aria-expanded="true" aria-keyshortcuts="Control+B" data-active="true" aria-label="收起会话栏" title="收起会话栏 (Ctrl+B / Ctrl+\ / [)">
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <rect x="2" y="2.5" width="12" height="11" rx="2"></rect>
      <path d="M6 2.5v11"></path>
      <path class="rail-ico-collapse" d="M11 6.25L9.25 8 11 9.75"></path>
      <path class="rail-ico-expand" d="M9.25 6.25L11 8l-1.75 1.75"></path>
    </svg>
    <span id="rail-toggle-dot" class="rail-toggle-dot" hidden aria-hidden="true"></span>
  </button>
  <div class="topbar-crumb">
    <span class="crumb-proj" id="crumb-proj-wrap"><span class="crumb-dot" id="crumb-dot"></span><span id="crumb-proj">Visual Reply</span></span>
    <span class="crumb-sep" aria-hidden="true">/</span>
    <div class="doc">
      <div id="doc-title" class="doc-title">等待内容</div>
      <div id="doc-sub" class="doc-sub"></div>
    </div>
  </div>
  <div class="topbar-end">
    <button type="button" id="back-btn" hidden>回到最新</button>
    <span id="status" class="status" data-state="online" title="连接中"><i></i><span>连接中</span></span>
    <button type="button" id="theme-btn" class="icon-btn" aria-label="切换浅色/深色主题" title="切换浅色 / 深色主题"></button>
    <div class="more-wrap">
      <button type="button" id="more-btn" class="icon-btn" aria-haspopup="true" aria-expanded="false" aria-controls="more-menu" aria-label="更多视图与设置" title="视图、历史与设置">
        <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <circle cx="3.5" cy="8" r="1.25"></circle>
          <circle cx="8" cy="8" r="1.25"></circle>
          <circle cx="12.5" cy="8" r="1.25"></circle>
        </svg>
      </button>
      <div id="more-menu" role="dialog" aria-label="视图与工作台设置" hidden>
        <div class="menu-group">
          <span class="menu-label">显示模式</span>
          <div class="seg" id="view-switch" role="group" aria-label="视图切换">
            <button type="button" data-view="reading">阅读</button>
            <button type="button" data-view="mindmap">脑图</button>
            <button type="button" data-view="split">双栏</button>
          </div>
        </div>
        <div class="menu-group">
          <span class="menu-label">历史轮次</span>
          <select id="history-select" aria-label="历史记录"><option value="">最新内容</option></select>
        </div>
        <div class="menu-group">
          <span class="menu-label">工作台行为</span>
          <div class="menu-row">
            <button type="button" id="mode-btn" title="锁定当前会话，或跟随全局最新">跟随全局</button>
            <button type="button" id="feed-btn">全局时间线</button>
          </div>
        </div>
        <div id="more-meta" class="menu-meta">等待发布</div>
      </div>
    </div>
  </div>
</header>
<div id="new-reply-banner" hidden>
  <span id="new-reply-banner-text">本会话有新回复</span>
  <span class="spacer"></span>
  <button type="button" id="new-reply-jump">切到最新</button>
  <button type="button" id="new-reply-dismiss">忽略</button>
</div>
<div id="shell">
  <aside id="session-rail" data-open="true" aria-label="会话列表">
    <div class="rail-inner">
      <div class="rail-head">
        <span class="rail-title" id="rail-title">会话</span>
        <button type="button" id="rail-close" class="rail-close" aria-label="关闭会话栏" aria-controls="session-rail" aria-keyshortcuts="Control+B" title="收起会话栏 (Ctrl+B / Ctrl+\ / [)">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="2" y="2.5" width="12" height="11" rx="2"></rect>
            <path d="M6 2.5v11M10.5 6.25L8.5 8l2 1.75"></path>
          </svg>
        </button>
      </div>
      <div class="rail-subbar" id="rail-subbar">
        <div class="rail-tabs" id="rail-tabs" role="group" aria-label="会话筛选">
          <button type="button" data-filter="all" data-active="true">全部</button>
          <button type="button" data-filter="unread">未读</button>
          <button type="button" data-filter="pinned">置顶</button>
        </div>
        <button type="button" id="rail-fold-all" class="rail-fold-btn" data-action="collapse" aria-label="全部折叠" title="一键折叠全部项目分组与会话">
          <svg class="rail-fold-ico-collapse" width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M4.5 3.5L8 7l3.5-3.5M4.5 12.5L8 9l3.5 3.5"></path>
          </svg>
          <svg class="rail-fold-ico-expand" width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M4.5 6.5L8 3l3.5 3.5M4.5 9.5L8 13l3.5-3.5"></path>
          </svg>
          <span id="rail-fold-label">全部折叠</span>
        </button>
      </div>
      <div class="rail-list" id="rail-list" role="tree" aria-label="项目 · 会话 · 回复"></div>
      <div class="rail-list" id="feed-list" hidden></div>
    </div>
  </aside>
  <div id="rail-backdrop" hidden aria-hidden="true"></div>
  <button type="button" id="rail-reopen" class="rail-reopen" hidden aria-controls="session-rail" aria-label="展开会话栏" title="展开会话栏 (Ctrl+B / Ctrl+\ / [)">
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M4.25 2.5L7.75 6l-3.5 3.5"></path>
    </svg>
  </button>
  <main id="stage">
    <section id="pane-primary" class="pane-set mode-md view-reading" data-pane="primary">
      <div class="pane-frame">
        <section id="reading-pane" class="pane" data-pane-role="reading">
          <article id="content" class="markdown-body pane-content" hidden></article>
          <div id="empty" class="empty pane-empty">还没有内容。让 Agent 发布一条回复即可在此看到。</div>
        </section>
        <section id="mindmap-pane" class="pane" data-pane-role="mindmap">
          <svg id="mindmap-svg" class="pane-mindmap-svg"></svg>
          <div id="mindmap-empty" class="empty pane-mindmap-empty" hidden>脑图库未加载</div>
        </section>
        <section id="canvas-pane" class="pane" data-pane-role="canvas">
          <div id="canvas-root" class="pane-canvas-root"></div>
        </section>
        <section id="artifact-pane" class="pane" data-pane-role="artifact" data-sub="full">
          <iframe id="artifact-frame" class="pane-artifact-frame" sandbox="allow-scripts" referrerpolicy="no-referrer" title="HTML Artifact"></iframe>
          <pre id="artifact-source" class="pane-artifact-source" hidden></pre>
        </section>
      </div>
    </section>
    <section id="pane-secondary" class="pane-set mode-md view-reading" data-pane="secondary" hidden>
      <div class="pane-bar">
        <div class="doc">
          <div class="pane-doc-title doc-title">分屏会话</div>
          <div class="pane-doc-sub doc-sub"></div>
        </div>
        <div class="spacer"></div>
        <div class="seg view-switch" role="group" aria-label="分屏视图切换">
          <button type="button" data-view="reading">阅读</button>
          <button type="button" data-view="mindmap">脑图</button>
          <button type="button" data-view="split">双栏</button>
        </div>
        <select class="sec-reply-select" aria-label="分屏回复轮次"><option value="">最新</option></select>
        <select class="sec-session-select" aria-label="分屏会话"></select>
        <button type="button" class="sec-close" title="关闭分屏">关闭分屏</button>
      </div>
      <div class="pane-frame">
        <section class="pane" data-pane-role="reading">
          <article class="markdown-body pane-content" hidden></article>
          <div class="empty pane-empty">分屏会话还没有内容。</div>
        </section>
        <section class="pane" data-pane-role="mindmap">
          <svg class="pane-mindmap-svg"></svg>
          <div class="empty pane-mindmap-empty" hidden>脑图库未加载</div>
        </section>
        <section class="pane" data-pane-role="canvas">
          <div class="pane-canvas-root"></div>
        </section>
        <section class="pane" data-pane-role="artifact" data-sub="full">
          <iframe class="pane-artifact-frame" sandbox="allow-scripts" referrerpolicy="no-referrer" title="HTML Artifact"></iframe>
          <pre class="pane-artifact-source" hidden></pre>
        </section>
      </div>
    </section>
  </main>
</div>
<div id="menu-backdrop" hidden aria-hidden="true"></div>
<div id="drawer-backdrop" aria-hidden="true"></div>
<aside id="drawer" aria-hidden="true" inert aria-label="详情抽屉">
  <div class="drawer-head">
    <div class="drawer-head-main">
      <div id="drawer-kicker" class="drawer-kicker"></div>
      <div id="drawer-title" class="drawer-title"></div>
      <div id="drawer-tags" class="drawer-tags"></div>
    </div>
    <button type="button" id="drawer-close" class="drawer-close" aria-label="关闭详情">&#215;</button>
  </div>
  <div class="drawer-body">
    <div id="drawer-summary" class="drawer-summary" hidden></div>
    <div id="drawer-details" class="markdown-body"></div>
    <div id="drawer-files" class="drawer-files" hidden>
      <div class="drawer-files-title">相关文件</div>
      <div id="drawer-files-list"></div>
    </div>
  </div>
  <div class="drawer-foot"><span>点击画布元素查看详情</span><span>Esc 关闭</span></div>
</aside>
<div id="toast" hidden></div>
<script src="https://cdn.jsdelivr.net/npm/d3@7/dist/d3.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/marked@12.0.2/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/markmap-lib@0.15/dist/browser/index.js"></script>
<script src="https://cdn.jsdelivr.net/npm/markmap-view@0.15/dist/browser/index.js"></script>
<script>
(function () {
  'use strict';

  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  function safeStorageGet(key) {
    try { return localStorage.getItem(key); } catch (err) { return null; }
  }

  function safeStorageSet(key, value) {
    try { localStorage.setItem(key, String(value)); return true; } catch (err) { return false; }
  }

  var desktopRailPref = null;

  var VIEWS = {
    md: [{ id: 'reading', label: '阅读' }, { id: 'mindmap', label: '脑图' }, { id: 'split', label: '双栏' }],
    canvas: [{ id: 'canvas', label: '视觉画布' }, { id: 'raw', label: '原始数据' }],
    html: [{ id: 'full', label: '全屏' }, { id: 'source', label: '源码' }]
  };

  var app = {
    theme: safeStorageGet('vr.theme') || (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'),
    mode: 'global',
    layout: 'h',
    railView: 'sessions',
    filter: 'all',
    sessions: [],
    boards: [],
    replies: {},
    globalSeq: 0,
    lastHandledSeq: 0,
    latestSessionId: '',
    latestReplyId: '',
    lastSeen: {},
    collapsedGroups: {},
    expandedSessions: {},
    loadingReplies: {},
    pendingBanner: null,
    sse: null,
    polling: false
  };
  function readStoredMap(key) {
    try {
      var value = JSON.parse(localStorage.getItem(key) || '{}');
      return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
    } catch (err) {
      return {};
    }
  }
  app.lastSeen = readStoredMap('vr.lastSeen');
  app.collapsedGroups = readStoredMap('vr.collapsedGroups');
  app.expandedSessions = readStoredMap('vr.expandedSessions');

  var drawer = $('#drawer');
  var mmdSeq = 0;

  /* ---------- 基础工具 ---------- */

  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var escapeAttr = escapeHtml;

  function toText(value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'string') return value;
    try { return '```json\n' + JSON.stringify(value, null, 2) + '\n```'; }
    catch (err) { return String(value); }
  }

  function clock() {
    var d = new Date();
    var p = function (n) { return n < 10 ? '0' + n : '' + n; };
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }

  function fmtTime(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    var p = function (n) { return n < 10 ? '0' + n : '' + n; };
    return (d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function toast(message) {
    var box = $('#toast');
    box.innerHTML = '';
    var span = document.createElement('span');
    span.textContent = message;
    box.appendChild(span);
    box.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { box.hidden = true; }, 2600);
  }

  /* 跨会话新回复：带一个「查看」按钮，不打断当前阅读 */
  function toastAction(message, actionLabel, onAction) {
    var box = $('#toast');
    box.innerHTML = '';
    var span = document.createElement('span');
    span.textContent = message;
    box.appendChild(span);
    if (actionLabel) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'toast-action';
      btn.textContent = actionLabel;
      btn.addEventListener('click', function () {
        box.hidden = true;
        onAction();
      });
      box.appendChild(btn);
    }
    box.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { box.hidden = true; }, 8000);
  }

  function setStatus(mode, text) {
    var el = $('#status');
    el.dataset.state = mode;
    el.title = text;
    el.lastElementChild.textContent = text;
  }

  function fetchJSON(url) {
    return fetch(url, { cache: 'no-store' }).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    });
  }

  function postJSON(url, payload) {
    return fetch(url, {
      method: 'POST',
      cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {})
    }).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    });
  }

  function sanitizeHtml(rawHtml) {
    if (!rawHtml) return '';
    if (typeof document === 'undefined' || !document.createElement) return escapeHtml(rawHtml);
    var tpl = document.createElement('template');
    tpl.innerHTML = String(rawHtml);
    var blocked = {
      SCRIPT: true, IFRAME: true, OBJECT: true, EMBED: true,
      STYLE: true, LINK: true, META: true, BASE: true, FORM: true,
      SVG: true, MATH: true, FOREIGNOBJECT: true, ANIMATE: true,
      SET: true, ANIMATETRANSFORM: true, ANIMATEMOTION: true, USE: true,
      TEMPLATE: true, NOSCRIPT: true
    };
    var urlAttrs = { href: true, src: true, 'xlink:href': true, action: true, formaction: true };
    function isSafeUrl(val) {
      var trimmed = String(val || '').replace(/[\u0000-\u0020]+/g, '').toLowerCase();
      if (!trimmed || trimmed.charAt(0) === '#' || trimmed.charAt(0) === '/') return true;
      if (/^(https?:|mailto:|tel:)/.test(trimmed)) return true;
      return !/^[a-z][a-z0-9+.-]*:/.test(trimmed);
    }
    function walk(node) {
      var children = Array.prototype.slice.call(node.childNodes || []);
      children.forEach(function (child) {
        if (child.nodeType === 1) {
          var tag = String(child.tagName || '').toUpperCase();
          if (blocked[tag]) {
            child.remove();
            return;
          }
          var attrs = Array.prototype.slice.call(child.attributes || []);
          attrs.forEach(function (attr) {
            var name = String(attr.name || '').toLowerCase();
            if (name.indexOf('on') === 0 || name === 'srcdoc') {
              child.removeAttribute(attr.name);
            } else if (urlAttrs[name] && !isSafeUrl(attr.value)) {
              child.removeAttribute(attr.name);
            }
          });
          walk(child);
        }
      });
    }
    walk(tpl.content);
    return tpl.innerHTML;
  }

  function decodeCssEscapes(str) {
    if (!str) return '';
    return String(str).replace(/\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?|\\([^\r\n\f])/g, function (_, hex, ch) {
      if (ch) return ch;
      var cp = parseInt(hex, 16);
      if (!cp || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff)) return '\ufffd';
      try { return String.fromCodePoint(cp); } catch (err) { return '\ufffd'; }
    });
  }

  function stripCssFunctionCall(str, fnPattern) {
    var src = String(str || '');
    var re = new RegExp(fnPattern, 'gi');
    var out = '';
    var cursor = 0;
    var m;
    while ((m = re.exec(src)) !== null) {
      var start = m.index;
      if (start < cursor) {
        re.lastIndex = cursor;
        continue;
      }
      out += src.slice(cursor, start) + 'none';
      var depth = 0;
      var i = start + m[0].length - 1;
      for (; i < src.length; i++) {
        var ch = src[i];
        if (ch === '"' || ch === "'") {
          var q = ch;
          i++;
          while (i < src.length) {
            if (src[i] === '\\') { i += 2; continue; }
            if (src[i] === q) break;
            i++;
          }
          continue;
        }
        if (ch === '(') depth++;
        else if (ch === ')') {
          depth--;
          if (depth === 0) { i++; break; }
        }
      }
      cursor = i;
      re.lastIndex = cursor;
    }
    return out + src.slice(cursor);
  }

  function sanitizeVisualCss(rawCss) {
    if (!rawCss || typeof rawCss !== 'string') return '';
    var s = decodeCssEscapes(rawCss.replace(/\/\*[\s\S]*?\*\//g, ''));
    s = s.replace(/\/\*[\s\S]*?\*\//g, '');
    s = s.replace(/@(?:import|charset|namespace)\b[^;{}]*(?:;|$)/gi, '');
    s = s.replace(new RegExp('@font-face\\s*\\x7b[^\\x7d]*\\x7d', 'gi'), '');
    s = stripCssFunctionCall(s, '(?:-webkit-)?image-set\\s*\\(');
    s = stripCssFunctionCall(s, 'cross-fade\\s*\\(');
    s = stripCssFunctionCall(s, 'element\\s*\\(');
    s = stripCssFunctionCall(s, 'expression\\s*\\(');
    s = s.replace(/(?:-moz-binding|behavior)\s*:[^;{}]+;?/gi, '');
    s = s.replace(/url\s*\(([^)]*)\)/gi, function (full, inner) {
      var trimmed = String(inner || '').trim().replace(/^['"]|['"]$/g, '').trim();
      if (/^#[a-zA-Z][a-zA-Z0-9_-]*$/.test(trimmed)) return 'url(' + trimmed + ')';
      return 'none';
    });
    return s;
  }

  function sanitizeVisualHtml(rawHtml) {
    if (!rawHtml) return { html: '', styles: [] };
    if (typeof document === 'undefined' || !document.createElement) {
      return { html: escapeHtml(rawHtml), styles: [] };
    }
    var tpl = document.createElement('template');
    tpl.innerHTML = String(rawHtml);
    var blocked = {
      SCRIPT: true, IFRAME: true, OBJECT: true, EMBED: true,
      LINK: true, META: true, BASE: true, FORM: true,
      INPUT: true, TEXTAREA: true, SELECT: true, OPTION: true,
      FOREIGNOBJECT: true, ANIMATE: true, SET: true,
      ANIMATETRANSFORM: true, ANIMATEMOTION: true, ANIMATECOLOR: true,
      USE: true, IMAGE: true, FEIMAGE: true,
      TEMPLATE: true, NOSCRIPT: true, AUDIO: true, VIDEO: true, SOURCE: true, TRACK: true
    };
    var blockedAttrs = {
      srcdoc: true, 'xlink:href': true, srcset: true, imagesrcset: true,
      poster: true, ping: true, background: true, formaction: true, action: true
    };
    var svgUrlAttrs = {
      fill: true, stroke: true, 'clip-path': true, mask: true, filter: true,
      'marker-start': true, 'marker-mid': true, 'marker-end': true, cursor: true
    };
    var styles = [];
    function isSafeClickHref(val) {
      var trimmed = String(val || '').replace(/[\u0000-\u0020]+/g, '').toLowerCase();
      if (!trimmed || trimmed.charAt(0) === '#' || trimmed.charAt(0) === '/') return true;
      if (/^(https?:|mailto:|tel:)/.test(trimmed)) return true;
      return !/^[a-z][a-z0-9+.-]*:/.test(trimmed);
    }
    function walk(node) {
      var children = Array.prototype.slice.call(node.childNodes || []);
      children.forEach(function (child) {
        if (child.nodeType === 1) {
          var tag = String(child.tagName || '').toUpperCase();
          if (tag === 'STYLE') {
            var cssText = sanitizeVisualCss(child.textContent || '');
            if (cssText.trim()) styles.push(cssText);
            child.remove();
            return;
          }
          if (blocked[tag]) {
            child.remove();
            return;
          }
          var attrs = Array.prototype.slice.call(child.attributes || []);
          attrs.forEach(function (attr) {
            var name = String(attr.name || '').toLowerCase();
            if (name.indexOf('on') === 0 || blockedAttrs[name]) {
              child.removeAttribute(attr.name);
            } else if (name === 'style') {
              var cleanDecl = sanitizeVisualCss(attr.value || '');
              if (cleanDecl.trim()) child.setAttribute('style', cleanDecl);
              else child.removeAttribute('style');
            } else if (svgUrlAttrs[name]) {
              var cleanSvgVal = sanitizeVisualCss(attr.value || '').trim();
              if (cleanSvgVal) child.setAttribute(attr.name, cleanSvgVal);
              else child.removeAttribute(attr.name);
            } else if (name === 'src') {
              var sVal = String(attr.value || '').trim();
              if (!/^(\/|#|\.\/|\.\.\/)/.test(sVal) || /^\/\//.test(sVal)) {
                child.removeAttribute(attr.name);
              }
            } else if (name === 'href') {
              if (tag !== 'A' || !isSafeClickHref(attr.value)) {
                child.removeAttribute(attr.name);
              }
            }
          });
          walk(child);
        }
      });
    }
    walk(tpl.content);
    return { html: tpl.innerHTML, styles: styles };
  }

  function renderMarkdown(text) {
    if (!text) return '';
    if (!window.marked) return '<pre>' + escapeHtml(text) + '</pre>';
    try { return sanitizeHtml(marked.parse(String(text), { gfm: true, breaks: false })); }
    catch (err) { return '<pre>' + escapeHtml(text) + '</pre>'; }
  }

  /* ---------- 项目级主题色注册表（Per-Project Accent） ---------- */

  var PROJECT_THEMES = [
    { key: 'teal',       light: '#0f766e', lightSoft: 'rgba(15, 118, 110, .10)', dark: '#2dd4bf', darkSoft: 'rgba(45, 212, 191, .14)' },
    { key: 'indigo',     light: '#4338ca', lightSoft: 'rgba(67, 56, 202, .10)',  dark: '#818cf8', darkSoft: 'rgba(129, 140, 248, .15)' },
    { key: 'terracotta', light: '#c2410c', lightSoft: 'rgba(194, 65, 12, .10)',  dark: '#fb923c', darkSoft: 'rgba(251, 146, 60, .15)' },
    { key: 'plum',       light: '#7e22ce', lightSoft: 'rgba(126, 34, 206, .10)', dark: '#c084fc', darkSoft: 'rgba(192, 132, 252, .15)' },
    { key: 'emerald',    light: '#047857', lightSoft: 'rgba(4, 120, 87, .10)',   dark: '#34d399', darkSoft: 'rgba(52, 211, 153, .14)' },
    { key: 'cobalt',     light: '#1d4ed8', lightSoft: 'rgba(29, 78, 216, .10)',  dark: '#60a5fa', darkSoft: 'rgba(96, 165, 250, .15)' },
    { key: 'rose',       light: '#be123c', lightSoft: 'rgba(190, 18, 60, .10)',  dark: '#fb7185', darkSoft: 'rgba(251, 113, 133, .15)' },
    { key: 'amber',      light: '#b45309', lightSoft: 'rgba(180, 83, 9, .11)',   dark: '#fbbf24', darkSoft: 'rgba(251, 191, 36, .15)' }
  ];

  function parseHexRgb(hex) {
    var clean = String(hex || '').replace('#', '').trim();
    if (clean.length === 3) clean = clean[0] + clean[0] + clean[1] + clean[1] + clean[2] + clean[2];
    if (!/^[0-9a-f]{6}$/i.test(clean)) return null;
    return [parseInt(clean.slice(0, 2), 16), parseInt(clean.slice(2, 4), 16), parseInt(clean.slice(4, 6), 16)];
  }

  function hexToSoftRgba(hex, alpha) {
    var rgb = parseHexRgb(hex);
    if (!rgb) return 'rgba(15, 118, 110, ' + alpha + ')';
    return 'rgba(' + rgb[0] + ', ' + rgb[1] + ', ' + rgb[2] + ', ' + alpha + ')';
  }

  function relativeLuminance(hex) {
    var rgb = parseHexRgb(hex);
    if (!rgb) return 0.2;
    var lin = rgb.map(function (c) {
      var s = c / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
  }

  function contrastRatio(hexA, hexB) {
    var l1 = relativeLuminance(hexA);
    var l2 = relativeLuminance(hexB);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  }

  function accentContrastFg(hex) {
    return contrastRatio(hex, '#0d1117') >= contrastRatio(hex, '#ffffff') ? '#0d1117' : '#ffffff';
  }

  function hashProjectName(name) {
    var s = String(name || '').trim().toLowerCase();
    var h = 2166136261;
    for (var i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }

  function resolveProjectTheme(projectName, explicitAccent, mode) {
    var isDark = (mode || app.theme) === 'dark';
    var bgHex = isDark ? '#0d1117' : '#ffffff';
    var exp = String(explicitAccent || '').trim();
    if (exp) {
      var low = exp.toLowerCase();
      for (var i = 0; i < PROJECT_THEMES.length; i++) {
        if (PROJECT_THEMES[i].key === low) {
          var t = PROJECT_THEMES[i];
          var acc = isDark ? t.dark : t.light;
          return { key: t.key, accent: acc, soft: isDark ? t.darkSoft : t.lightSoft, fg: accentContrastFg(acc) };
        }
      }
      if (/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(exp) && contrastRatio(exp, bgHex) >= 4.5) {
        return { key: 'custom', accent: exp, soft: hexToSoftRgba(exp, isDark ? 0.16 : 0.10), fg: accentContrastFg(exp) };
      }
    }
    var pname = String(projectName || '').trim();
    var entry = pname ? PROJECT_THEMES[hashProjectName(pname) % PROJECT_THEMES.length] : PROJECT_THEMES[0];
    var accent = isDark ? entry.dark : entry.light;
    return { key: entry.key, accent: accent, soft: isDark ? entry.darkSoft : entry.lightSoft, fg: accentContrastFg(accent) };
  }

  function resolvePaneProject(pane, doc) {
    if (doc && doc.project) return String(doc.project).trim();
    if (pane.boardId) {
      var board = app.boards.find(function (b) { return b.id === pane.boardId; });
      if (board && board.project) return String(board.project).trim();
    }
    var sid = (doc && doc.session_id) || pane.sessionId;
    if (sid) {
      var session = app.sessions.find(function (s) { return s.id === sid; });
      if (session && session.project) return String(session.project).trim();
    }
    return '';
  }

  function postArtifactTheme(pane) {
    if (!pane) return;
    var pt = pane.viewer.projectTheme || resolveProjectTheme(pane.viewer.project, pane.viewer.explicitAccent, app.theme);
    var msg = {
      type: 'vr-theme',
      theme: app.theme,
      accent: pt.accent,
      accentSoft: pt.soft,
      accentFg: pt.fg
    };
    if (pane.viewer.mode === 'html' && pane.artifactFrame && pane.artifactFrame.contentWindow) {
      try { pane.artifactFrame.contentWindow.postMessage(msg, '*'); } catch (err) { /* ignore */ }
    }
    if (pane.canvasRoot) {
      $$('.vis-iframe', pane.canvasRoot).forEach(function (frame) {
        if (frame && frame.contentWindow) {
          try { frame.contentWindow.postMessage(msg, '*'); } catch (err) { /* ignore */ }
        }
      });
    }
  }

  function applyPaneTheme(pane) {
    if (!pane || !pane.el) return;
    var pt = resolveProjectTheme(pane.viewer.project, pane.viewer.explicitAccent, app.theme);
    pane.viewer.projectTheme = pt;
    pane.el.style.setProperty('--accent', pt.accent);
    pane.el.style.setProperty('--accent-soft', pt.soft);
    pane.el.style.setProperty('--accent-fg', pt.fg);
    pane.el.dataset.projectTheme = pt.key;
    if (pane.name === 'primary') {
      document.documentElement.style.setProperty('--accent', pt.accent);
      document.documentElement.style.setProperty('--accent-soft', pt.soft);
      document.documentElement.style.setProperty('--accent-fg', pt.fg);
    }
    postArtifactTheme(pane);
  }

  function setTheme(theme, rerender) {
    app.theme = theme;
    document.documentElement.dataset.theme = theme;
    safeStorageSet('vr.theme', theme);
    var tBtn = $('#theme-btn');
    if (tBtn) {
      tBtn.innerHTML = theme === 'dark'
        ? '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><circle cx="8" cy="8" r="3"></circle><path d="M8 1.8v1.4M8 12.8v1.4M1.8 8h1.4M12.8 8h1.4M3.6 3.6l1 1M11.4 11.4l1 1M12.4 3.6l-1 1M4.6 11.4l-1 1"></path></svg>'
        : '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13.2 9.8A5.4 5.4 0 0 1 6.2 2.8a5.4 5.4 0 1 0 7 7Z"></path></svg>';
      tBtn.title = theme === 'dark' ? '切换到浅色主题' : '切换到深色主题';
      tBtn.setAttribute('aria-label', tBtn.title);
    }
    if (typeof panes !== 'undefined' && panes) {
      [panes.primary, panes.secondary].forEach(function (pane) {
        if (pane) applyPaneTheme(pane);
      });
    }
    if (window.mermaid) {
      try {
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme: theme === 'dark' ? 'dark' : 'default',
          flowchart: { curve: 'basis', htmlLabels: true },
          sequence: { mirrorActors: false }
        });
      } catch (err) { /* 初始化失败时保持默认配置 */ }
    }
    if (rerender) {
      renderRail();
      [panes.primary, panes.secondary].forEach(function (pane) {
        var v = pane.viewer;
        if (v.mode !== 'md' || !v.content) return;
        renderReading(pane, v.content);
        if (v.mm && typeof v.mm.destroy === 'function') {
          try { v.mm.destroy(); } catch (err) { /* ignore */ }
          v.mm = null;
        }
        renderMindmap(pane, v.content);
      });
    }
  }

  /* ---------- 双窗格 ---------- */

  function createPane(root, name) {
    var pane = {
      name: name,
      el: root,
      content: $('.pane-content', root),
      empty: $('.pane-empty', root),
      mindmapPane: $('[data-pane-role="mindmap"]', root),
      mindmapSvg: $('[data-pane-role="mindmap"] svg', root),
      mindmapEmpty: $('.pane-mindmap-empty', root),
      canvasPane: $('[data-pane-role="canvas"]', root),
      canvasRoot: $('.pane-canvas-root', root),
      artifactPane: $('[data-pane-role="artifact"]', root),
      artifactFrame: $('.pane-artifact-frame', root),
      artifactSource: $('.pane-artifact-source', root),
      sessionId: '',
      replyId: '',
      boardId: '',
      viewingHistory: false,
      viewer: {
        mode: 'md', subview: 'reading', format: 'md', title: '', content: '',
        currentFile: null, canvasData: null, artifactSrc: '', mtime: 0, mm: null,
        drawer: {}, drawerSeq: 0, seq: 0,
        tables: {}, tableSeq: 0, charts: {}, chartSeq: 0
      }
    };
    if (name === 'primary') {
      pane.docTitle = $('#doc-title');
      pane.docSub = $('#doc-sub');
      pane.viewSwitch = $('#view-switch');
    } else {
      pane.docTitle = $('.pane-doc-title', root);
      pane.docSub = $('.pane-doc-sub', root);
      pane.viewSwitch = $('.view-switch', root);
    }
    return pane;
  }

  var panes = {
    primary: createPane($('#pane-primary'), 'primary'),
    secondary: createPane($('#pane-secondary'), 'secondary')
  };

  function rebuildViewSwitch(pane) {
    var box = pane.viewSwitch;
    if (!box) return;
    box.innerHTML = '';
    VIEWS[pane.viewer.mode].forEach(function (v) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.dataset.view = v.id;
      btn.textContent = v.label;
      btn.addEventListener('click', function () {
        pane.viewer.subview = v.id;
        applySubview(pane);
        if (pane.name === 'primary') closeMoreMenu(true);
      });
      box.appendChild(btn);
    });
  }

  function setMode(pane, mode, opts) {
    var v = pane.viewer;
    var changed = v.mode !== mode;
    v.mode = mode;
    pane.el.classList.remove('mode-md', 'mode-canvas', 'mode-html');
    pane.el.classList.add('mode-' + mode);
    if (pane.name === 'primary') {
      document.body.classList.remove('mode-md', 'mode-canvas', 'mode-html');
      document.body.classList.add('mode-' + mode);
    }
    var ids = VIEWS[mode].map(function (x) { return x.id; });
    if (changed) {
      var saved = mode === 'md' ? safeStorageGet('vr.sub.md') : null;
      v.subview = saved && ids.indexOf(saved) >= 0 ? saved : ids[0];
      if (!(opts && opts.keepDrawer)) closeDrawer();
    } else if (ids.indexOf(v.subview) < 0) {
      v.subview = ids[0];
    }
    rebuildViewSwitch(pane);
  }

  function applySubview(pane, opts) {
    var v = pane.viewer;
    if (!(opts && opts.keepDrawer) && v.mode === 'md' && pane.name === 'primary') closeDrawer();
    $$('button', pane.viewSwitch).forEach(function (btn) {
      btn.dataset.active = String(btn.dataset.view === v.subview);
    });
    if (pane.name === 'primary' && v.mode === 'md') {
      safeStorageSet('vr.sub.md', v.subview);
    }
    pane.el.classList.remove('view-reading', 'view-mindmap', 'view-split');
    if (v.mode === 'md') {
      var sub = ['reading', 'mindmap', 'split'].indexOf(v.subview) >= 0 ? v.subview : 'reading';
      pane.el.classList.add('view-' + sub);
      if (pane.name === 'primary') {
        ['reading', 'mindmap', 'split'].forEach(function (name) {
          document.body.classList.toggle('view-' + name, name === sub);
        });
      }
      if (sub !== 'reading') setTimeout(function () { fitMindmap(pane); }, 60);
      return;
    }
    pane.el.classList.add('view-reading');
    if (v.mode === 'canvas') {
      renderCanvas(pane);
      return;
    }
    pane.artifactPane.dataset.sub = v.subview;
    pane.artifactFrame.hidden = v.subview === 'source';
    pane.artifactSource.hidden = v.subview !== 'source';
    syncArtifact(pane);
  }

  /* ---------- Markdown 阅读 / 脑图（兼容模式） ---------- */

  function extractMermaid(md) {
    var blocks = [];
    var text = md.replace(/^[ \t]*```mermaid[ \t]*\r?\n([\s\S]*?)^[ \t]*```[ \t]*$/gm, function (m, code) {
      blocks.push(code);
      return '\n\n@@MM_BLOCK_' + (blocks.length - 1) + '@@\n\n';
    });
    return { text: text, blocks: blocks };
  }

  function injectMermaid(html, blocks) {
    var make = function (code) {
      return '<div class="mermaid-block" data-code="' + encodeURIComponent(code) +
        '"><span class="mermaid-hint">图表渲染中</span></div>';
    };
    html = html.replace(/<p>\s*@@MM_BLOCK_(\d+)@@\s*<\/p>/g, function (m, i) {
      return make(blocks[parseInt(i, 10)] || '');
    });
    html = html.replace(/@@MM_BLOCK_(\d+)@@/g, function (m, i) {
      return make(blocks[parseInt(i, 10)] || '');
    });
    return html;
  }

  function buildSections(root) {
    var nodes = Array.prototype.slice.call(root.childNodes);
    var stack = [{ level: 0, body: root }];
    nodes.forEach(function (node) {
      var isHeading = node.nodeType === 1 && /^H[1-6]$/.test(node.tagName);
      if (!isHeading) {
        stack[stack.length - 1].body.appendChild(node);
        return;
      }
      var level = parseInt(node.tagName.slice(1), 10);
      while (stack.length > 1 && stack[stack.length - 1].level >= level) stack.pop();
      var parent = stack[stack.length - 1].body;
      var sec = document.createElement('section');
      sec.className = 'sec';
      var body = document.createElement('div');
      body.className = 'sec-body';
      parent.appendChild(sec);
      sec.appendChild(node);
      sec.appendChild(body);
      node.title = '点击折叠 / 展开';
      node.addEventListener('click', function () {
        var sel = window.getSelection && String(window.getSelection());
        if (sel) return;
        sec.classList.toggle('collapsed');
      });
      stack.push({ level: level, body: body });
    });
  }

  function wrapTables(root) {
    $$('table', root).forEach(function (table) {
      if (table.classList.contains('exp-tbl')) return;
      if (table.parentElement && (table.parentElement.classList.contains('table-wrap') ||
          table.parentElement.classList.contains('tbl-scroll'))) return;
      var wrap = document.createElement('div');
      wrap.className = 'table-wrap';
      table.parentNode.insertBefore(wrap, table);
      wrap.appendChild(table);
    });
  }

  function markExternalLinks(root) {
    $$('a[href]', root).forEach(function (a) {
      var href = a.getAttribute('href') || '';
      if (/^https?:\/\//i.test(href)) {
        a.target = '_blank';
        a.rel = 'noreferrer noopener';
      }
    });
  }

  function renderReading(pane, md) {
    if (!window.marked) {
      pane.content.innerHTML = '<pre>' + escapeHtml(md) + '</pre>';
      return;
    }
    var extracted = extractMermaid(md);
    var html = marked.parse(extracted.text, { gfm: true, breaks: false });
    pane.content.innerHTML = injectMermaid(html, extracted.blocks);
    buildSections(pane.content);
    wrapTables(pane.content);
    markExternalLinks(pane.content);
    renderDiagrams(pane);
  }

  function renderDiagrams(pane) {
    var nodes = $$('.mermaid-block', pane.content);
    if (!nodes.length) return;
    if (!window.mermaid) {
      nodes.forEach(function (node) {
        node.innerHTML = '<pre class="diagram-error">图表库未加载，需要网络访问 CDN。</pre>';
      });
      return;
    }
    nodes.reduce(function (chain, node) {
      return chain.then(function () {
        var code = decodeURIComponent(node.dataset.code || '');
        if (!code.trim()) return;
        var id = 'mmd-' + (++mmdSeq);
        return mermaid.render(id, code).then(function (result) {
          node.innerHTML = result.svg;
          node.classList.add('rendered');
          if (result.bindFunctions) result.bindFunctions(node);
        }).catch(function (err) {
          node.innerHTML = '<pre class="diagram-error">' + escapeHtml(String(err && err.message || err)) + '</pre>';
          node.classList.add('failed');
        });
      });
    }, Promise.resolve());
  }

  function renderMindmap(pane, md) {
    var lib = window.markmap;
    var fallback = pane.mindmapEmpty;
    if (!lib || !lib.Transformer || !lib.Markmap) {
      fallback.hidden = false;
      fallback.textContent = '脑图库未加载，需要网络访问 CDN。';
      return;
    }
    fallback.hidden = true;
    var clean = md.replace(/^[ \t]*```mermaid[ \t]*\r?\n[\s\S]*?^[ \t]*```[ \t]*$/gm, '');
    var root;
    try {
      root = new lib.Transformer().transform(clean).root;
    } catch (err) {
      fallback.hidden = false;
      fallback.textContent = '无法生成脑图：' + (err && err.message ? err.message : err);
      return;
    }
    try {
      if (!pane.viewer.mm) {
        pane.viewer.mm = lib.Markmap.create(pane.mindmapSvg, {
          duration: 220,
          maxWidth: 300,
          spacingVertical: 8,
          paddingX: 12,
          colorFreezeLevel: 2,
          initialExpandLevel: -1
        }, root);
      } else {
        pane.viewer.mm.setData(root);
      }
      fitMindmap(pane);
    } catch (err) {
      fallback.hidden = false;
      fallback.textContent = '脑图渲染失败：' + (err && err.message ? err.message : err);
    }
  }

  function fitMindmap(pane) {
    if (!pane.viewer.mm) return;
    var box = pane.mindmapPane;
    if (!box || box.clientWidth < 60 || box.clientHeight < 60) return;
    requestAnimationFrame(function () {
      try { pane.viewer.mm.fit(); } catch (err) { /* ignore */ }
    });
  }

  /* ---------- HTML Artifact ---------- */

  function artifactUrl(pane) {
    var v = pane.viewer;
    if (!v.content || !v.content.trim()) return 'about:blank';
    if (pane.boardId) {
      return '/artifact/board/' + encodeURIComponent(pane.boardId) + '?_=' + (v.mtime || 0);
    }
    if (v.sessionId && v.replyId) {
      return '/artifact/session/' + encodeURIComponent(v.sessionId) + '/' + encodeURIComponent(v.replyId);
    }
    if (v.currentFile) return '/artifact/history/' + encodeURIComponent(v.currentFile);
    return '/artifact/latest?_=' + (v.mtime || 0);
  }

  function artifactFrameUrl(pane, rawUrl) {
    if (!rawUrl || rawUrl === 'about:blank') return 'about:blank';
    var pt = pane.viewer.projectTheme || resolveProjectTheme(pane.viewer.project, pane.viewer.explicitAccent, app.theme);
    var sep = rawUrl.indexOf('?') >= 0 ? '&' : '?';
    return rawUrl + sep + 'themed=1&theme=' + encodeURIComponent(app.theme) + '&accent=' + encodeURIComponent(pt.accent);
  }

  function syncArtifact(pane) {
    var rawUrl = artifactUrl(pane);
    if (rawUrl === pane.viewer.artifactKey) {
      postArtifactTheme(pane);
      return;
    }
    var frameUrl = artifactFrameUrl(pane, rawUrl);
    pane.viewer.artifactKey = rawUrl;
    pane.viewer.artifactSrc = frameUrl;
    pane.artifactFrame.onload = function () { postArtifactTheme(pane); };
    pane.artifactFrame.src = frameUrl;
    var source = pane.artifactSource;
    if (rawUrl === 'about:blank') { source.textContent = '还没有内容。'; return; }
    fetch(rawUrl, { cache: 'no-store' }).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.text();
    }).then(function (text) {
      source.textContent = text;
    }).catch(function (err) {
      source.textContent = '源码加载失败：' + err.message;
    });
  }

  /* ---------- 顶栏更多菜单 Popover ---------- */

  function moreMenuOpen() {
    var menu = $('#more-menu');
    return !!(menu && !menu.hidden);
  }

  function openMoreMenu() {
    var menu = $('#more-menu');
    var btn = $('#more-btn');
    var backdrop = $('#menu-backdrop');
    if (!menu || !btn) return;
    hideAllTableTips();
    menu.hidden = false;
    btn.setAttribute('aria-expanded', 'true');
    if (backdrop) backdrop.hidden = false;
  }

  function closeMoreMenu(restoreFocus) {
    var menu = $('#more-menu');
    var btn = $('#more-btn');
    var backdrop = $('#menu-backdrop');
    if (!menu || menu.hidden) return;
    var hadFocus = document.activeElement && menu.contains(document.activeElement);
    menu.hidden = true;
    if (btn) btn.setAttribute('aria-expanded', 'false');
    if (backdrop) backdrop.hidden = true;
    if ((restoreFocus || hadFocus) && btn && typeof btn.focus === 'function') {
      btn.focus();
    }
  }

  /* ---------- Inspector 抽屉（两个窗格共用，悬浮滑出 + 焦点隔离） ---------- */

  function registerDrawer(pane, payload) {
    var key = 'd' + (++pane.viewer.drawerSeq);
    pane.viewer.drawer[key] = payload;
    return key;
  }

  var drawerPrevFocus = null;
  var drawerPrevTarget = null;

  function setDrawerBackgroundInert(flag) {
    ['#topbar', '#new-reply-banner', '#shell'].forEach(function (sel) {
      var el = $(sel);
      if (!el) return;
      el.inert = !!flag;
      if (flag) el.setAttribute('aria-hidden', 'true');
      else el.removeAttribute('aria-hidden');
    });
  }

  function openDrawer(payload, sourceTarget) {
    if (!payload) return;
    if (typeof closeMoreMenu === 'function') closeMoreMenu(false);
    hideAllTableTips();
    if (!drawerOpen()) {
      var ae = document.activeElement;
      while (ae && ae.shadowRoot && ae.shadowRoot.activeElement) {
        ae = ae.shadowRoot.activeElement;
      }
      drawerPrevFocus = ae && ae !== document.body ? ae : null;
      drawerPrevTarget = sourceTarget || null;
    } else if (sourceTarget) {
      drawerPrevTarget = sourceTarget;
    }
    $('#drawer-kicker').textContent = payload.kicker || '详情';
    $('#drawer-title').textContent = payload.title || '';
    var tags = $('#drawer-tags');
    tags.innerHTML = '';
    (payload.tags || []).filter(Boolean).forEach(function (tag) {
      var span = document.createElement('span');
      span.className = 'badge';
      span.textContent = tag;
      tags.appendChild(span);
    });
    var summary = $('#drawer-summary');
    if (payload.summary) {
      summary.hidden = false;
      summary.textContent = payload.summary;
    } else {
      summary.hidden = true;
      summary.textContent = '';
    }
    var details = toText(payload.details);
    $('#drawer-details').innerHTML = details ? renderMarkdown(details) : '<p style="color:var(--fg-muted)">没有更多细节。</p>';
    $$('#drawer-details a[href]').forEach(function (a) {
      if (/^https?:\/\//i.test(a.getAttribute('href') || '')) {
        a.target = '_blank';
        a.rel = 'noreferrer noopener';
      }
    });
    var files = Array.isArray(payload.files) ? payload.files.filter(Boolean) : [];
    var filesBox = $('#drawer-files');
    var list = $('#drawer-files-list');
    list.innerHTML = files.map(function (f) {
      return '<span class="file-chip">' + escapeHtml(f) + '</span>';
    }).join('');
    filesBox.hidden = !files.length;
    drawer.inert = false;
    drawer.classList.add('open');
    drawer.setAttribute('aria-hidden', 'false');
    document.body.classList.add('drawer-open');
    setDrawerBackgroundInert(true);
    $('.drawer-body', drawer).scrollTop = 0;
    var closeBtn = $('#drawer-close');
    if (closeBtn && typeof closeBtn.focus === 'function') {
      try { closeBtn.focus({ preventScroll: true }); } catch (err) { closeBtn.focus(); }
    }
  }

  function closeDrawer() {
    var wasOpen = drawerOpen();
    var hadFocus = document.activeElement && drawer.contains(document.activeElement);
    drawer.classList.remove('open');
    drawer.setAttribute('aria-hidden', 'true');
    drawer.inert = true;
    document.body.classList.remove('drawer-open');
    setDrawerBackgroundInert(false);
    if (wasOpen && (hadFocus || !document.activeElement || document.activeElement === document.body)) {
      var restored = false;
      if (drawerPrevTarget && drawerPrevTarget.kind === 'iframe' && typeof visualIframeRegistry !== 'undefined') {
        var entry = visualIframeRegistry[drawerPrevTarget.token];
        var targetFrame = (entry && entry.iframe && entry.iframe.isConnected) ? entry.iframe : null;
        if (!targetFrame && drawerPrevTarget.visKey && typeof panes !== 'undefined' && panes) {
          var iPane = panes[drawerPrevTarget.paneName];
          if (iPane && iPane.canvasRoot && typeof iPane.canvasRoot.querySelectorAll === 'function') {
            var iframes = iPane.canvasRoot.querySelectorAll('.vis-iframe');
            for (var fi = 0; fi < iframes.length; fi++) {
              if (iframes[fi].dataset && iframes[fi].dataset.visKey === drawerPrevTarget.visKey) {
                targetFrame = iframes[fi];
                break;
              }
            }
          }
        }
        if (targetFrame && targetFrame.contentWindow) {
          try { targetFrame.focus({ preventScroll: true }); } catch (err) { try { targetFrame.focus(); } catch (e2) {} }
          try {
            targetFrame.contentWindow.postMessage({ type: 'vr-restore-focus', key: drawerPrevTarget.key || '' }, '*');
            restored = true;
          } catch (err) { /* ignore */ }
        }
      }
      if (!restored && drawerPrevFocus && (drawerPrevFocus.isConnected || document.contains(drawerPrevFocus)) && typeof drawerPrevFocus.focus === 'function') {
        try { drawerPrevFocus.focus({ preventScroll: true }); } catch (err) { drawerPrevFocus.focus(); }
        restored = true;
      }
      if (!restored && drawerPrevTarget && drawerPrevTarget.kind === 'shadow' && typeof panes !== 'undefined' && panes) {
        var targetPane = panes[drawerPrevTarget.paneName];
        if (targetPane && targetPane.canvasRoot && typeof targetPane.canvasRoot.querySelectorAll === 'function') {
          var host = null;
          var hosts = targetPane.canvasRoot.querySelectorAll('.vis-host');
          if (drawerPrevTarget.visKey) {
            for (var hi = 0; hi < hosts.length; hi++) {
              if (hosts[hi].dataset && hosts[hi].dataset.visKey === drawerPrevTarget.visKey) {
                host = hosts[hi];
                break;
              }
            }
          }
          if (!host && !drawerPrevTarget.visKey && drawerPrevTarget.visId) {
            for (var hj = 0; hj < hosts.length; hj++) {
              if (hosts[hj].dataset && hosts[hj].dataset.visId === drawerPrevTarget.visId) {
                host = hosts[hj];
                break;
              }
            }
          }
          var sr = host && host.shadowRoot;
          if (sr) {
            var candidates = sr.querySelectorAll('[data-vr-drawer],[data-drawer]');
            var matched = [];
            for (var ci = 0; ci < candidates.length; ci++) {
              var cKey = candidates[ci].getAttribute('data-vr-drawer') || candidates[ci].getAttribute('data-drawer');
              if (cKey === drawerPrevTarget.key) matched.push(candidates[ci]);
            }
            var chosen = matched[drawerPrevTarget.keyIdx || 0] || matched[0] || null;
            if (chosen && typeof chosen.focus === 'function') {
              try { chosen.focus({ preventScroll: true }); } catch (err) { chosen.focus(); }
              restored = true;
            }
          }
        }
      }
      if (!restored && hadFocus && document.activeElement && typeof document.activeElement.blur === 'function') {
        document.activeElement.blur();
      }
    }
    drawerPrevFocus = null;
    drawerPrevTarget = null;
  }

  function drawerOpen() {
    return drawer.classList.contains('open');
  }
  /* ---------- Visual Canvas ---------- */

  function normalizeCanvas(data) {
    var out = {
      headline: data.headline || data.title || '',
      deck: typeof data.deck === 'string' ? data.deck : (typeof data.subtitle === 'string' ? data.subtitle : ''),
      accent: typeof data.accent === 'string' ? data.accent : '',
      toc: data.toc,
      badges: Array.isArray(data.badges) ? data.badges : [],
      sections: Array.isArray(data.sections) ? data.sections.slice() : []
    };
    if (!out.sections.length) {
      if (Array.isArray(data.nodes)) out.sections.push({ type: 'graph', nodes: data.nodes, edges: data.edges || [] });
      if (Array.isArray(data.cards)) out.sections.push({ type: 'bento', cards: data.cards });
      if (Array.isArray(data.steps)) out.sections.push({ type: 'steps', steps: data.steps });
      if (Array.isArray(data.kpis)) out.sections.push({ type: 'kpis', items: data.kpis });
      if (Array.isArray(data.tabs)) out.sections.push({ type: 'explorer', title: data.section_title || '', subtitle: data.explorer_subtitle || '', tabs: data.tabs, default_tab: data.default_tab, span: data.span });
      if (Array.isArray(data.bars)) out.sections.push({ type: 'bars', title: data.section_title || '', items: data.bars, max: data.max, unit: data.unit, baseline: data.baseline, baseline_label: data.baseline_label, span: data.span });
      if (typeof data.html === 'string' || typeof data.svg === 'string' || (data.visual && typeof data.visual === 'object')) {
        var vSrc = (data.visual && typeof data.visual === 'object') ? data.visual : data;
        out.sections.push({
          type: 'visual', title: data.section_title || vSrc.title || '',
          caption: vSrc.caption, html: vSrc.html, svg: vSrc.svg, css: vSrc.css,
          interactive: vSrc.interactive, height: vSrc.height, bleed: vSrc.bleed,
          drawers: vSrc.drawers, details: vSrc.details, files: vSrc.files, span: data.span
        });
      }
      if (Array.isArray(data.columns) && Array.isArray(data.rows)) {
        out.sections.push({
          type: 'table', title: data.section_title || '',
          columns: data.columns, rows: data.rows, groups: data.groups,
          baseline_id: data.baseline_id, show_delta: data.show_delta,
          searchable: data.searchable, caption: data.caption, note: data.note,
          filters: data.filters, filter_presets: data.filter_presets,
          default_filters: data.default_filters,
          column_filters: data.column_filters,
          column_filter_presets: data.column_filter_presets,
          default_column_filters: data.default_column_filters,
          span: data.span
        });
      }
      if (data.chart_type || ((Array.isArray(data.matrix) || Array.isArray(data.cells))
          && Array.isArray(data.x_labels))) {
        var chart = {};
        Object.keys(data).forEach(function (k) { chart[k] = data[k]; });
        chart.type = 'chart';
        chart.title = data.section_title || '';
        chart.span = data.span;
        out.sections.push(chart);
      }
      if (typeof data.prose === 'string') {
        out.sections.push({ type: 'prose', title: data.section_title || '', content: data.prose, tone: data.tone, span: data.span });
      }
    }
    return out;
  }

  function renderKpis(sec) {
    var items = Array.isArray(sec.items) ? sec.items : [];
    if (!items.length) return '';
    return '<div class="kpi-grid">' + items.map(function (it) {
      var status = it.status || 'info';
      return '<div class="kpi" data-status="' + escapeAttr(status) + '">' +
        '<span class="kpi-dot"></span>' +
        '<div class="kpi-value">' + escapeHtml(it.value === undefined ? '' : it.value) + '</div>' +
        '<div class="kpi-label">' + escapeHtml(it.label || '') + '</div>' +
        (it.note ? '<div class="kpi-note">' + escapeHtml(it.note) + '</div>' : '') +
        '</div>';
    }).join('') + '</div>';
  }

/* ==== VR_TABLE_CORE_START ==== */
  /* 纯表格计算，不依赖 DOM；test_visual_reply.py 会把这段抽出来在 node vm 里跑。 */
  var TableCore = (function () {
    'use strict';

    var EPS = 1e-9;
    var EXCLUDED_AUTO_KEYS = [
      'id', 'cells', 'details', 'files', 'summary',
      'is_baseline', 'emphasis', 'divider_before', 'tags', 'category'
    ];

    function finite(v) {
      if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
      var n = Number(v);
      return isFinite(n) ? n : null;
    }

    function parseCell(raw) {
      var out = {
        raw: raw, num: null, text: '', note: '', status: '', hasDisplay: false,
        bar: false, max: null, sub: ''
      };
      if (raw === null || raw === undefined) return out;
      if (typeof raw === 'object') {
        var value = raw.value;
        out.note = raw.note === null || raw.note === undefined ? '' : String(raw.note);
        out.status = raw.status === null || raw.status === undefined ? '' : String(raw.status);
        out.bar = !!raw.bar;
        out.max = finite(raw.max);
        out.sub = raw.sub === null || raw.sub === undefined ? '' : String(raw.sub);
        if (typeof raw.display === 'string') {
          out.hasDisplay = true;
          out.text = raw.display;
        } else {
          out.text = value === null || value === undefined ? '' : String(value);
        }
        out.num = finite(value);
        return out;
      }
      out.text = String(raw);
      out.num = finite(raw);
      return out;
    }

    function getCell(row, key) {
      if (!row || typeof row !== 'object' || !key) return parseCell(undefined);
      var raw;
      if (row.cells && typeof row.cells === 'object'
          && Object.prototype.hasOwnProperty.call(row.cells, key)) {
        raw = row.cells[key];
      } else if (Object.prototype.hasOwnProperty.call(row, key)) {
        raw = row[key];
      }
      return parseCell(raw);
    }

    function isBlankCell(cell) {
      if (!cell || cell.num !== null) return false;
      var text = String(cell.text || '').trim().toLowerCase();
      return text === '' || text === '-' || text === '--' || text === '\u2014'
        || text === '\u2013' || text === 'n/a' || text === 'na' || text === 'null';
    }

    function effectiveHighlight(col) {
      if (!col || typeof col !== 'object') return 'none';
      if (col.highlight === 'max' || col.highlight === 'min' || col.highlight === 'none') {
        return col.highlight;
      }
      if (col.higher_is_better === true) return 'max';
      if (col.higher_is_better === false) return 'min';
      return 'none';
    }

    function rankColumns(columns, rows) {
      var out = {};
      (Array.isArray(columns) ? columns : []).forEach(function (col) {
        if (!col || !col.key) return;
        var values = [];
        (Array.isArray(rows) ? rows : []).forEach(function (row) {
          var num = getCell(row, col.key).num;
          if (num === null) return;
          for (var i = 0; i < values.length; i++) {
            if (Math.abs(values[i] - num) < EPS) return;
          }
          values.push(num);
        });
        var mode = effectiveHighlight(col);
        if (!values.length || mode === 'none') {
          out[col.key] = { best: null, second: null };
          return;
        }
        values.sort(function (a, b) { return mode === 'max' ? b - a : a - b; });
        out[col.key] = { best: values[0], second: values.length > 1 ? values[1] : null };
      });
      return out;
    }

    function inferDecimals(col, values) {
      if (col && typeof col.decimals === 'number' && isFinite(col.decimals) && col.decimals >= 0) {
        return Math.max(0, Math.min(4, Math.round(col.decimals)));
      }
      var fractional = false;
      (Array.isArray(values) ? values : []).forEach(function (raw) {
        var num = finite(raw);
        if (num === null) return;
        if (Math.abs(num - Math.round(num)) > EPS) fractional = true;
      });
      return fractional ? 1 : 0;
    }

    function formatNumber(value, decimals) {
      var num = finite(value);
      if (num === null) return '';
      var d = finite(decimals);
      d = d === null ? 2 : Math.max(0, Math.min(4, Math.round(d)));
      var text = num.toFixed(d);
      if (/^-0(\.0+)?$/.test(text)) text = text.slice(1);
      return text;
    }

    function computeDelta(num, baseNum, col, decimals) {
      var cur = finite(num);
      var base = finite(baseNum);
      if (cur === null || base === null) return null;
      var diff = cur - base;
      var d = finite(decimals);
      d = d === null ? 2 : Math.max(0, Math.min(4, Math.round(d)));
      var body = Math.abs(diff).toFixed(d);
      if (body.indexOf('.') >= 0) body = body.replace(/0+$/, '').replace(/\.$/, '');
      var sign = diff > EPS ? '+' : (diff < -EPS ? '-' : '');
      var unit = col && col.delta_unit ? String(col.delta_unit) : '';
      var tone = 'zero';
      if (Math.abs(diff) >= EPS) {
        var higherBetter = !(col && col.higher_is_better === false);
        tone = (diff > 0) === higherBetter ? 'pos' : 'neg';
      }
      return { diff: diff, text: sign + body + unit, tone: tone };
    }

    function sortRows(rows, colKey, dir, pinnedTopIds) {
      var pinned = {};
      (Array.isArray(pinnedTopIds) ? pinnedTopIds : []).forEach(function (id) {
        pinned[String(id)] = true;
      });
      var sign = dir === 'asc' ? 1 : -1;
      var decorated = (Array.isArray(rows) ? rows : []).map(function (row, idx) {
        return { row: row, idx: idx };
      });
      decorated.sort(function (a, b) {
        var pinA = pinned[String(a.row && a.row.id)] ? 1 : 0;
        var pinB = pinned[String(b.row && b.row.id)] ? 1 : 0;
        if (pinA !== pinB) return pinB - pinA;
        var cellA = getCell(a.row, colKey);
        var cellB = getCell(b.row, colKey);
        var blankA = isBlankCell(cellA);
        var blankB = isBlankCell(cellB);
        if (blankA !== blankB) return blankA ? 1 : -1;
        if (blankA && blankB) return a.idx - b.idx;
        if (cellA.num !== null && cellB.num !== null) {
          if (Math.abs(cellA.num - cellB.num) > EPS) return sign * (cellA.num - cellB.num);
          return a.idx - b.idx;
        }
        if (cellA.num !== null) return -1;
        if (cellB.num !== null) return 1;
        var cmp = String(cellA.text).localeCompare(String(cellB.text));
        return cmp !== 0 ? sign * cmp : a.idx - b.idx;
      });
      return decorated.map(function (item) { return item.row; });
    }

    function filterRows(rows, columns, query) {
      var needle = String(query === null || query === undefined ? '' : query).trim().toLowerCase();
      var list = Array.isArray(rows) ? rows : [];
      if (!needle) return list.slice();
      var cols = (Array.isArray(columns) ? columns : []).filter(function (c) { return c && c.key; });
      return list.filter(function (row) {
        var parts = [];
        if (cols.length) {
          cols.forEach(function (col) { parts.push(getCell(row, col.key).text); });
        } else {
          Object.keys(row || {}).forEach(function (key) {
            if (key === 'details' || key === 'files' || key === 'cells' || key === 'tags' || key === 'category') return;
            parts.push(parseCell(row[key]).text);
          });
        }
        return parts.join(' ').toLowerCase().indexOf(needle) >= 0;
      });
    }

    function rowTags(row) {
      var raw = [];
      if (row && Array.isArray(row.tags) && row.tags.length) {
        raw = row.tags;
      } else if (row && typeof row.tags === 'string' && row.tags) {
        raw = [row.tags];
      } else if (row && typeof row.category === 'string' && row.category) {
        raw = [row.category];
      } else if (row && Array.isArray(row.category) && row.category.length) {
        raw = row.category;
      }
      var out = [];
      var seen = {};
      raw.forEach(function (item) {
        if (item === null || item === undefined) return;
        var s = String(item).trim();
        if (!s || seen[s]) return;
        seen[s] = true;
        out.push(s);
      });
      return out;
    }

    function inferColumns(columns, rows) {
      var cols = (Array.isArray(columns) ? columns : []).map(function (col) {
        if (typeof col === 'string') return { key: col, label: col };
        return col;
      }).filter(function (col) { return col && col.key; });
      if (cols.length) return cols;
      var list = Array.isArray(rows) ? rows : [];
      if (list.length && list[0] && typeof list[0] === 'object') {
        Object.keys(list[0]).forEach(function (key) {
          if (EXCLUDED_AUTO_KEYS.indexOf(key) >= 0) return;
          cols.push({ key: key, label: key });
        });
      }
      return cols;
    }

    function normalizeFilters(filters) {
      var out = [];
      var seen = {};
      (Array.isArray(filters) ? filters : []).forEach(function (item) {
        var key = '';
        var label = '';
        if (typeof item === 'string') {
          key = item.trim();
          label = key;
        } else if (item && typeof item === 'object' && item.key !== undefined && item.key !== null) {
          key = String(item.key).trim();
          label = item.label !== undefined && item.label !== null && String(item.label).trim()
            ? String(item.label).trim() : key;
        }
        if (!key || seen[key]) return;
        seen[key] = true;
        out.push({ key: key, label: label });
      });
      return out;
    }

    function validateFilterKeys(keys, filters) {
      var defs = normalizeFilters(filters);
      if (!defs.length || !Array.isArray(keys)) return [];
      var allowed = {};
      defs.forEach(function (f) { allowed[f.key] = true; });
      var out = [];
      var seen = {};
      keys.forEach(function (k) {
        if (k === null || k === undefined) return;
        var s = String(k).trim();
        if (!s || !allowed[s] || seen[s]) return;
        seen[s] = true;
        out.push(s);
      });
      return out;
    }

    function normalizeFilterPresets(presets, filters) {
      var defs = normalizeFilters(filters);
      if (!defs.length) return [];
      var out = [];
      var seen = {};
      (Array.isArray(presets) ? presets : []).forEach(function (p) {
        if (!p || typeof p !== 'object') return;
        var key = p.key !== undefined && p.key !== null ? String(p.key).trim() : '';
        if (!key || seen[key]) return;
        var values = validateFilterKeys(p.values, defs);
        if (!values.length) return;
        seen[key] = true;
        var label = p.label !== undefined && p.label !== null && String(p.label).trim()
          ? String(p.label).trim() : key;
        out.push({ key: key, label: label, values: values });
      });
      return out;
    }

    function hasMatchingTag(row, activeSet) {
      var tags = rowTags(row);
      for (var i = 0; i < tags.length; i++) {
        if (activeSet[tags[i]]) return true;
      }
      return false;
    }

    function isBaselineExcluded(rows, baselineId, activeFilters) {
      var baseId = baselineId === null || baselineId === undefined ? '' : String(baselineId);
      if (!baseId) return false;
      var active = Array.isArray(activeFilters) ? activeFilters : [];
      if (!active.length) return false;
      var list = Array.isArray(rows) ? rows : [];
      var baseRow = null;
      for (var i = 0; i < list.length; i++) {
        if (list[i] && String(list[i].id) === baseId) { baseRow = list[i]; break; }
      }
      if (!baseRow) return false;
      var activeSet = {};
      active.forEach(function (k) { activeSet[String(k)] = true; });
      return !hasMatchingTag(baseRow, activeSet);
    }

    function filterByTags(rows, activeFilters, opts) {
      var list = Array.isArray(rows) ? rows : [];
      var active = Array.isArray(activeFilters) ? activeFilters : [];
      if (!active.length) return list.slice();
      var options = opts || {};
      var baseId = options.baselineId === null || options.baselineId === undefined ? '' : String(options.baselineId);
      var pinBaseline = !!options.pinBaseline;
      var activeSet = {};
      active.forEach(function (k) { activeSet[String(k)] = true; });
      var baseRow = null;
      var matched = [];
      list.forEach(function (row) {
        if (!row) return;
        var isBase = baseId && String(row.id) === baseId;
        if (hasMatchingTag(row, activeSet)) {
          matched.push(row);
        } else if (isBase && pinBaseline) {
          baseRow = row;
        }
      });
      return baseRow ? [baseRow].concat(matched) : matched;
    }

    function selectRows(opts) {
      var o = opts || {};
      var rows = filterByTags(o.rows, o.activeFilters, {
        baselineId: o.baselineId,
        pinBaseline: o.pinBaseline
      });
      rows = filterRows(rows, o.columns, o.query);
      if (o.sortKey) {
        rows = sortRows(rows, o.sortKey, o.sortDir, o.baselineId ? [o.baselineId] : []);
      }
      return rows;
    }

    function countByFilter(rows, filters) {
      var list = Array.isArray(rows) ? rows : [];
      var defs = normalizeFilters(filters);
      var counts = {};
      defs.forEach(function (f) { counts[f.key] = 0; });
      list.forEach(function (row) {
        rowTags(row).forEach(function (tag) {
          if (Object.prototype.hasOwnProperty.call(counts, tag)) counts[tag] += 1;
        });
      });
      return { total: list.length, counts: counts };
    }

    function isPresetActive(activeFilters, presetValues) {
      var active = Array.isArray(activeFilters) ? activeFilters : [];
      var values = Array.isArray(presetValues) ? presetValues : [];
      if (!values.length || !active.length) return false;
      var aSet = {};
      var aCount = 0;
      active.forEach(function (k) {
        var s = String(k);
        if (!aSet[s]) { aSet[s] = true; aCount += 1; }
      });
      var vSet = {};
      var vCount = 0;
      values.forEach(function (k) {
        var s = String(k);
        if (!vSet[s]) { vSet[s] = true; vCount += 1; }
      });
      if (aCount !== vCount) return false;
      var keys = Object.keys(vSet);
      for (var i = 0; i < keys.length; i++) {
        if (!aSet[keys[i]]) return false;
      }
      return true;
    }

    function reconcileFilterState(saved, current) {
      var cur = current || {};
      var defs = normalizeFilters(cur.filters);
      if (!defs.length) {
        return {
          activeFilters: [],
          pinBaseline: saved && typeof saved.pinBaseline === 'boolean' ? saved.pinBaseline : !!cur.pinBaseline
        };
      }
      if (!saved || !saved.hasFilters) {
        return {
          activeFilters: validateFilterKeys(cur.activeFilters, defs),
          pinBaseline: !!cur.pinBaseline
        };
      }
      return {
        activeFilters: validateFilterKeys(saved.activeFilters, defs),
        pinBaseline: typeof saved.pinBaseline === 'boolean' ? saved.pinBaseline : !!cur.pinBaseline
      };
    }

    function normalizeColumnFilters(columnFilters, columns) {
      var cols = Array.isArray(columns) ? columns : [];
      var colSet = {};
      cols.forEach(function (c) {
        if (c && c.key !== undefined && c.key !== null) colSet[String(c.key)] = true;
      });
      var hasCols = Object.keys(colSet).length > 0;
      var out = [];
      var seen = {};
      (Array.isArray(columnFilters) ? columnFilters : []).forEach(function (item) {
        if (!item || typeof item !== 'object') return;
        var key = item.key !== undefined && item.key !== null ? String(item.key).trim() : '';
        if (!key || seen[key]) return;
        var rawCols = Array.isArray(item.cols) ? item.cols : [];
        var validCols = [];
        var seenCol = {};
        rawCols.forEach(function (ck) {
          if (ck === null || ck === undefined) return;
          var s = String(ck).trim();
          if (!s || seenCol[s]) return;
          if (hasCols && !colSet[s]) return;
          seenCol[s] = true;
          validCols.push(s);
        });
        if (!validCols.length) return;
        seen[key] = true;
        var label = item.label !== undefined && item.label !== null && String(item.label).trim()
          ? String(item.label).trim() : key;
        out.push({ key: key, label: label, cols: validCols });
      });
      return out;
    }

    function validateColumnFilterKeys(keys, columnFilters) {
      if (!Array.isArray(columnFilters) || !columnFilters.length || !Array.isArray(keys)) return [];
      var allowed = {};
      columnFilters.forEach(function (f) {
        if (f && f.key) allowed[String(f.key)] = true;
      });
      var out = [];
      var seen = {};
      keys.forEach(function (k) {
        if (k === null || k === undefined) return;
        var s = String(k).trim();
        if (!s || !allowed[s] || seen[s]) return;
        seen[s] = true;
        out.push(s);
      });
      return out;
    }

    function normalizeColumnFilterPresets(presets, columnFilters) {
      if (!Array.isArray(columnFilters) || !columnFilters.length) return [];
      var out = [];
      var seen = {};
      (Array.isArray(presets) ? presets : []).forEach(function (p) {
        if (!p || typeof p !== 'object') return;
        var key = p.key !== undefined && p.key !== null ? String(p.key).trim() : '';
        if (!key || seen[key]) return;
        var values = validateColumnFilterKeys(p.values, columnFilters);
        if (!values.length) return;
        seen[key] = true;
        var label = p.label !== undefined && p.label !== null && String(p.label).trim()
          ? String(p.label).trim() : key;
        out.push({ key: key, label: label, values: values });
      });
      return out;
    }

    function selectVisibleColumns(columns, columnFilters, activeColumnFilters) {
      var cols = (Array.isArray(columns) ? columns : []).filter(function (c) { return c && c.key; });
      var defs = Array.isArray(columnFilters) ? columnFilters : [];
      var active = Array.isArray(activeColumnFilters) ? activeColumnFilters : [];
      if (!defs.length || !active.length) return cols.slice();
      var managed = {};
      defs.forEach(function (g) {
        (Array.isArray(g.cols) ? g.cols : []).forEach(function (ck) { managed[String(ck)] = true; });
      });
      var activeGroupSet = {};
      active.forEach(function (k) { activeGroupSet[String(k)] = true; });
      var activeColSet = {};
      defs.forEach(function (g) {
        if (!activeGroupSet[String(g.key)]) return;
        (Array.isArray(g.cols) ? g.cols : []).forEach(function (ck) { activeColSet[String(ck)] = true; });
      });
      return cols.filter(function (col) {
        var k = String(col.key);
        return !managed[k] || !!activeColSet[k];
      });
    }

    function reconcileColumnFilterState(saved, current) {
      var cur = current || {};
      var defs = Array.isArray(cur.columnFilters) ? cur.columnFilters : [];
      if (!defs.length) return { activeColumnFilters: [] };
      if (!saved || !saved.hasColumnFilters) {
        return { activeColumnFilters: validateColumnFilterKeys(cur.activeColumnFilters, defs) };
      }
      return { activeColumnFilters: validateColumnFilterKeys(saved.activeColumnFilters, defs) };
    }

    function normalizeRows(rows) {
      return (Array.isArray(rows) ? rows : []).map(function (row, idx) {
        var copy = {};
        Object.keys(row || {}).forEach(function (key) { copy[key] = row[key]; });
        var id = row && row.id !== undefined && row.id !== null ? String(row.id) : '';
        copy.id = id || 'r' + idx;
        copy.tags = rowTags(row);
        return copy;
      });
    }

    function resolveBaselineId(rows, explicitId) {
      var list = Array.isArray(rows) ? rows : [];
      var target = explicitId === null || explicitId === undefined ? '' : String(explicitId);
      if (target) {
        for (var i = 0; i < list.length; i++) {
          if (String((list[i] && list[i].id) || '') === target) return target;
        }
      }
      for (var j = 0; j < list.length; j++) {
        if (list[j] && list[j].is_baseline) return String(list[j].id || '');
      }
      return '';
    }

    function normalizeGroups(columns, groups) {
      var cols = Array.isArray(columns) ? columns : [];
      if (!Array.isArray(groups) || !groups.length) return [];
      var indexOf = {};
      cols.forEach(function (col, i) { indexOf[col.key] = i; });
      var out = [];
      var cursor = 0;
      groups.forEach(function (group) {
        if (!group) return;
        var start = cursor;
        var span = 0;
        if (Array.isArray(group.cols) && group.cols.length) {
          var indexes = [];
          group.cols.forEach(function (key) {
            if (Object.prototype.hasOwnProperty.call(indexOf, key)) indexes.push(indexOf[key]);
          });
          if (!indexes.length) return;
          start = Math.min.apply(null, indexes);
          var end = Math.max.apply(null, indexes);
          span = end - start + 1;
          var expected = cols.slice(start, end + 1).map(function (col) { return col.key; });
          if (expected.length !== group.cols.length) return;
          for (var k = 0; k < expected.length; k++) {
            if (expected[k] !== group.cols[k]) return;
          }
        } else {
          span = Math.round(Number(group.span) || 0);
          start = cursor;
        }
        if (span <= 0 || start + span > cols.length) return;
        out.push({ label: String(group.label || ''), span: span, start: start });
        cursor = start + span;
      });
      out.sort(function (a, b) { return a.start - b.start; });
      var prevEnd = 0;
      for (var i = 0; i < out.length; i++) {
        if (out[i].start < prevEnd) return [];
        prevEnd = out[i].start + out[i].span;
      }
      return out;
    }

    function escapeLatex(text) {
      var sentinel = '@@VRBS@@';
      var value = text === null || text === undefined ? '' : String(text);
      return value
        .replace(/\\/g, sentinel)
        .replace(/&/g, '\\&')
        .replace(/%/g, '\\%')
        .replace(/\$/g, '\\$')
        .replace(/#/g, '\\#')
        .replace(/_/g, '\\_')
        .replace(/\{/g, '\\{')
        .replace(/\}/g, '\\}')
        .replace(/~/g, '\\textasciitilde{}')
        .replace(/\^/g, '\\textasciicircum{}')
        .replace(new RegExp(sentinel, 'g'), '\\textbackslash{}');
    }

    function alignOf(col, rows) {
      if (col.align === 'left' || col.align === 'center' || col.align === 'right') return col.align;
      var numeric = (Array.isArray(rows) ? rows : []).some(function (row) {
        return getCell(row, col.key).num !== null;
      });
      return numeric ? 'right' : 'left';
    }

    function headerLabel(col) {
      var label = col.label === undefined || col.label === null ? String(col.key) : String(col.label);
      return col.unit ? label + ' (' + col.unit + ')' : label;
    }

    function cellExportText(cell, col, decimals) {
      if (cell.hasDisplay) return cell.text;
      if (cell.num !== null) return formatNumber(cell.num, decimals);
      return cell.text;
    }

    function toLatex(columns, rows, groups, opts) {
      var cols = (Array.isArray(columns) ? columns : []).filter(function (c) { return c && c.key; });
      if (!cols.length) return '';
      var list = Array.isArray(rows) ? rows : [];
      var options = opts || {};
      var ranks = rankColumns(cols, list);
      var layout = cols.map(function (col) { return alignOf(col, list); })
        .map(function (a) { return a === 'right' ? 'r' : (a === 'center' ? 'c' : 'l'); }).join('');
      var decimals = {};
      cols.forEach(function (col) {
        decimals[col.key] = inferDecimals(col, list.map(function (row) {
          return getCell(row, col.key).num;
        }));
      });
      var lines = [];
      if (options.caption) {
        lines.push('\\begin{table}[htbp]');
        lines.push('\\centering');
      }
      lines.push('\\begin{tabular}{' + layout + '}');
      lines.push('\\toprule');
      var blocks = normalizeGroups(cols, groups);
      if (blocks.length) {
        var groupCells = [];
        var rules = [];
        var cursor = 0;
        blocks.forEach(function (block) {
          while (cursor < block.start) { groupCells.push(''); cursor += 1; }
          groupCells.push('\\multicolumn{' + block.span + '}{c}{' + escapeLatex(block.label) + '}');
          rules.push('\\cmidrule(lr){' + (block.start + 1) + '-' + (block.start + block.span) + '}');
          cursor = block.start + block.span;
        });
        while (cursor < cols.length) { groupCells.push(''); cursor += 1; }
        lines.push(groupCells.join(' & ') + ' \\\\');
        lines.push(rules.join(' '));
      }
      lines.push(cols.map(function (col) {
        return escapeLatex(col.label === undefined || col.label === null ? col.key : col.label);
      }).join(' & ') + ' \\\\');
      lines.push('\\midrule');
      list.forEach(function (row, rowIdx) {
        if (rowIdx > 0 && row && row.divider_before) lines.push('\\midrule');
        if (rowIdx === list.length - 1 && list.length > 1 && row && row.emphasis && !row.divider_before) {
          lines.push('\\midrule');
        }
        var cells = cols.map(function (col) {
          var cell = getCell(row, col.key);
          var text;
          if (cell.num !== null && !cell.hasDisplay) {
            text = formatNumber(cell.num, decimals[col.key]);
            var rank = ranks[col.key];
            if (rank && rank.best !== null && Math.abs(cell.num - rank.best) < EPS) {
              text = '\\textbf{' + text + '}';
            } else if (rank && rank.second !== null && Math.abs(cell.num - rank.second) < EPS) {
              text = '\\underline{' + text + '}';
            }
          } else {
            text = escapeLatex(cell.text);
          }
          return text;
        });
        lines.push(cells.join(' & ') + ' \\\\');
      });
      lines.push('\\bottomrule');
      lines.push('\\end{tabular}');
      if (options.caption) {
        lines.push('\\caption{' + escapeLatex(options.caption) + '}');
        lines.push('\\end{table}');
      }
      return lines.join('\n');
    }

    function toMarkdown(columns, rows, opts) {
      var cols = (Array.isArray(columns) ? columns : []).filter(function (c) { return c && c.key; });
      if (!cols.length) return '';
      var list = Array.isArray(rows) ? rows : [];
      var ranks = rankColumns(cols, list);
      var decimals = {};
      cols.forEach(function (col) {
        decimals[col.key] = inferDecimals(col, list.map(function (row) {
          return getCell(row, col.key).num;
        }));
      });
      function mdText(text) {
        return String(text === null || text === undefined ? '' : text)
          .replace(/\|/g, '\\|').replace(/\r?\n/g, ' ');
      }
      var head = '| ' + cols.map(function (col) { return mdText(headerLabel(col)); }).join(' | ') + ' |';
      var sep = '| ' + cols.map(function (col) {
        var align = alignOf(col, list);
        return align === 'center' ? ':---:' : (align === 'right' ? '---:' : ':---');
      }).join(' | ') + ' |';
      var body = list.map(function (row) {
        return '| ' + cols.map(function (col) {
          var cell = getCell(row, col.key);
          var text = mdText(cellExportText(cell, col, decimals[col.key]));
          if (cell.num !== null && !cell.hasDisplay) {
            var rank = ranks[col.key];
            if (rank && rank.best !== null && Math.abs(cell.num - rank.best) < EPS) text = '**' + text + '**';
            else if (rank && rank.second !== null && Math.abs(cell.num - rank.second) < EPS) text = '__' + text + '__';
          }
          return text;
        }).join(' | ') + ' |';
      });
      return [head, sep].concat(body).join('\n');
    }

    function csvCell(value) {
      var text = value === null || value === undefined ? '' : String(value);
      if (/[",\r\n]/.test(text)) return '"' + text.replace(/"/g, '""') + '"';
      return text;
    }

    function toCsv(columns, rows) {
      var cols = (Array.isArray(columns) ? columns : []).filter(function (c) { return c && c.key; });
      if (!cols.length) return '';
      var list = Array.isArray(rows) ? rows : [];
      var decimals = {};
      cols.forEach(function (col) {
        decimals[col.key] = inferDecimals(col, list.map(function (row) {
          return getCell(row, col.key).num;
        }));
      });
      var lines = [cols.map(function (col) { return csvCell(headerLabel(col)); }).join(',')];
      list.forEach(function (row) {
        lines.push(cols.map(function (col) {
          var cell = getCell(row, col.key);
          return csvCell(cellExportText(cell, col, decimals[col.key]));
        }).join(','));
      });
      return lines.join('\r\n');
    }

    function computeTipPosition(opts) {
      opts = opts || {};
      var pad = finite(opts.pad);
      if (pad === null || pad < 0) pad = 8;
      var gap = finite(opts.gap);
      if (gap === null || gap < 0) gap = 8;
      var viewport = opts.viewport || {};
      var vwRaw = finite(viewport.width);
      var vhRaw = finite(viewport.height);
      var vw = Math.max(1, vwRaw !== null ? vwRaw : 1024);
      var vh = Math.max(1, vhRaw !== null ? vhRaw : 768);
      var tip = opts.tip || {};
      var tw = Math.max(0, finite(tip.width) || 0);
      var th = Math.max(0, finite(tip.height) || 0);
      var minX = pad;
      var maxX = Math.max(pad, vw - tw - pad);
      var container = opts.container;
      if (container && finite(container.left) !== null && finite(container.right) !== null) {
        var cLeft = Math.max(pad, container.left + pad);
        var cRight = Math.min(vw - pad, container.right - pad);
        if (cRight - cLeft >= tw) {
          minX = cLeft;
          maxX = cRight - tw;
        }
      }
      var minY = pad;
      var maxY = Math.max(pad, vh - th - pad);
      var anchor = opts.anchor;
      var hasAnchor = !!(anchor && finite(anchor.left) !== null && finite(anchor.top) !== null
        && ((finite(anchor.width) || 0) > 0 || (finite(anchor.height) || 0) > 0));
      var x;
      var y;
      var placement = 'top';
      if (hasAnchor) {
        var aTop = anchor.top;
        var aBot = finite(anchor.bottom) !== null ? anchor.bottom : (aTop + (finite(anchor.height) || 0));
        x = Math.max(minX, Math.min(maxX, anchor.left));
        var topPos = aTop - th - gap;
        var botPos = aBot + gap;
        if (topPos >= minY) {
          y = topPos;
          placement = 'top';
        } else if (botPos <= maxY) {
          y = botPos;
          placement = 'bottom';
        } else if ((vh - pad - aBot) > (aTop - minY)) {
          y = Math.max(minY, Math.min(maxY, botPos));
          placement = 'bottom';
        } else {
          y = Math.max(minY, Math.min(maxY, topPos));
          placement = 'top';
        }
      } else {
        var pointer = opts.pointer || {};
        var px = finite(pointer.x);
        var py = finite(pointer.y);
        if (px === null) px = minX;
        if (py === null) py = minY;
        x = Math.max(minX, Math.min(maxX, px + 12));
        var pTop = py - th - 12;
        var pBot = py + 16;
        if (pTop >= minY) {
          y = pTop;
          placement = 'top';
        } else {
          y = Math.max(minY, Math.min(maxY, pBot));
          placement = 'bottom';
        }
      }
      return { left: Math.round(x), top: Math.round(y), placement: placement };
    }

    return {
      finite: finite,
      parseCell: parseCell,
      getCell: getCell,
      isBlankCell: isBlankCell,
      effectiveHighlight: effectiveHighlight,
      rankColumns: rankColumns,
      inferDecimals: inferDecimals,
      formatNumber: formatNumber,
      computeDelta: computeDelta,
      sortRows: sortRows,
      filterRows: filterRows,
      rowTags: rowTags,
      inferColumns: inferColumns,
      normalizeFilters: normalizeFilters,
      validateFilterKeys: validateFilterKeys,
      normalizeFilterPresets: normalizeFilterPresets,
      isBaselineExcluded: isBaselineExcluded,
      filterByTags: filterByTags,
      selectRows: selectRows,
      countByFilter: countByFilter,
      isPresetActive: isPresetActive,
      reconcileFilterState: reconcileFilterState,
      normalizeColumnFilters: normalizeColumnFilters,
      validateColumnFilterKeys: validateColumnFilterKeys,
      normalizeColumnFilterPresets: normalizeColumnFilterPresets,
      selectVisibleColumns: selectVisibleColumns,
      reconcileColumnFilterState: reconcileColumnFilterState,
      normalizeRows: normalizeRows,
      resolveBaselineId: resolveBaselineId,
      normalizeGroups: normalizeGroups,
      alignOf: alignOf,
      headerLabel: headerLabel,
      cellExportText: cellExportText,
      escapeLatex: escapeLatex,
      toLatex: toLatex,
      toMarkdown: toMarkdown,
      toCsv: toCsv,
      computeTipPosition: computeTipPosition
    };
  })();
  (typeof globalThis !== 'undefined' ? globalThis : this).TableCore = TableCore;
  /* ==== VR_TABLE_CORE_END ==== */
/* ==== VR_CHART_CORE_START ==== */
  /* 纯图表几何，不依赖 DOM 或任何第三方库；test_visual_reply.py 会抽出来在 node vm 里跑。 */
  var ChartCore = (function () {
    'use strict';

    var EPS = 1e-9;
    var PALETTE = 6;

    function finite(v) {
      if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
      var n = Number(v);
      return isFinite(n) ? n : null;
    }

    function clamp(v, lo, hi) {
      if (!isFinite(v)) return lo;
      return v < lo ? lo : (v > hi ? hi : v);
    }

    function r2(v) {
      if (!isFinite(v)) return 0;
      return Math.round(v * 100) / 100;
    }

    function colorOf(index) {
      return 'var(--vc-' + (Math.abs(Math.round(index)) % PALETTE) + ')';
    }

    function seriesKey(series, index) {
      if (series && series.name !== undefined && series.name !== null && String(series.name) !== '') {
        return String(series.name);
      }
      return 'S' + (index + 1);
    }

    function decimalsForStep(step) {
      var s = Math.abs(finite(step) === null ? 1 : step);
      if (!(s > 0)) return 0;
      var d = 0;
      while (d < 4 && Math.abs(s - Math.round(s)) > 1e-9) { s *= 10; d += 1; }
      return d;
    }

    function formatNumber(value, decimals) {
      var num = finite(value);
      if (num === null) return '';
      var d = finite(decimals);
      d = d === null ? 2 : Math.max(0, Math.min(4, Math.round(d)));
      var text = num.toFixed(d);
      if (/^-0(\.0+)?$/.test(text)) text = text.slice(1);
      return text;
    }

    function niceNum(range, round) {
      if (!(range > 0) || !isFinite(range)) return 1;
      var exp = Math.floor(Math.log(range) / Math.LN10);
      var frac = range / Math.pow(10, exp);
      var nice;
      if (round) nice = frac < 1.5 ? 1 : (frac < 3 ? 2 : (frac < 7 ? 5 : 10));
      else nice = frac <= 1 ? 1 : (frac <= 2 ? 2 : (frac <= 2.5 ? 2.5 : (frac <= 5 ? 5 : 10)));
      var out = nice * Math.pow(10, exp);
      return isFinite(out) && out > 0 ? out : 1;
    }

    function niceScale(rawMin, rawMax, targetTicks, includeZero) {
      var lo = finite(rawMin);
      var hi = finite(rawMax);
      if (lo === null) lo = 0;
      if (hi === null) hi = 0;
      if (includeZero) {
        lo = Math.min(lo, 0);
        hi = Math.max(hi, 0);
      }
      if (!(hi > lo)) {
        var base = Math.abs(lo) > EPS ? Math.abs(lo) : 1;
        if (Math.abs(hi - lo) < EPS) {
          lo = lo - base * 0.5;
          hi = hi + base * 0.5;
        } else {
          var swap = lo;
          lo = hi;
          hi = swap;
        }
        if (includeZero) {
          lo = Math.min(lo, 0);
          hi = Math.max(hi, 0);
        }
        if (!(hi > lo)) hi = lo + 1;
      }
      var want = finite(targetTicks);
      want = want === null ? 5 : Math.max(2, Math.min(12, Math.round(want)));
      var step = niceNum((hi - lo) / want, true);
      if (!(step > 0) || !isFinite(step)) step = 1;
      var start = Math.floor((lo + step * 1e-9) / step) * step;
      var end = Math.ceil((hi - step * 1e-9) / step) * step;
      if (!(end > start)) end = start + step;
      var count = Math.round((end - start) / step);
      if (!isFinite(count) || count < 1) {
        end = start + step;
        count = 1;
      }
      if (count > 60) {
        step = (end - start) / 60;
        count = 60;
      }
      var decimals = decimalsForStep(step);
      var ticks = [];
      for (var i = 0; i <= count; i++) {
        var v = start + step * i;
        var rounded = Number(v.toFixed(Math.min(6, decimals + 2)));
        ticks.push(isFinite(rounded) ? rounded : r2(start));
      }
      return {
        min: isFinite(start) ? r2(start) : 0,
        max: isFinite(end) ? r2(end) : 1,
        step: step,
        ticks: ticks,
        decimals: decimals
      };
    }

    function formatTick(value, step) {
      var num = finite(value);
      if (num === null) return '';
      var d = decimalsForStep(finite(step) === null ? 1 : step);
      return num.toFixed(Math.min(6, d));
    }

    function chartKind(spec) {
      var declared = spec && (spec.chart_type || spec.subtype);
      if (!declared) {
        if (Array.isArray(spec && spec.points)) return 'scatter';
        if ((Array.isArray(spec && spec.values) || Array.isArray(spec && spec.matrix)
             || Array.isArray(spec && spec.cells))
            && Array.isArray(spec && spec.x_labels)) return 'heatmap';
        if (Array.isArray(spec && spec.x) && Array.isArray(spec && spec.series)) return 'line';
        return 'bar';
      }
      var raw = String(declared).toLowerCase().replace(/\s+/g, '_');
      if (raw === 'grouped_bar' || raw === 'bar_chart' || raw === 'column' || raw === 'columns') return 'bar';
      if (raw === 'line_chart' || raw === 'lines') return 'line';
      if (raw === 'bubble' || raw === 'pareto' || raw === 'scatter_plot') return 'scatter';
      if (raw === 'matrix' || raw === 'heat_map') return 'heatmap';
      return raw;
    }

    function textWidth(text) {
      var out = 0;
      var value = String(text === null || text === undefined ? '' : text);
      for (var i = 0; i < value.length; i++) {
        out += value.charCodeAt(i) > 0xff ? 12 : 6.4;
      }
      return out;
    }

    function clipText(text, max) {
      var value = String(text === null || text === undefined ? '' : text);
      if (value.length <= max) return value;
      return value.slice(0, Math.max(1, max - 1)) + '\u2026';
    }

    function padOf(spec, kind) {
      var left = 62;
      if (kind === 'heatmap') left = 88;
      if (kind === 'line' || kind === 'scatter') left = 66;
      if (spec && spec.y_label) left += 14;
      return { top: 26, right: 24, bottom: 54, left: left };
    }

    function plotOf(width, height, pad) {
      var w = Math.max(40, width - pad.left - pad.right);
      var h = Math.max(40, height - pad.top - pad.bottom);
      return { x: pad.left, y: pad.top, w: r2(w), h: r2(h) };
    }

    function ticksWithY(scale, yOf) {
      return (scale.ticks || []).map(function (value) {
        return { value: value, y: r2(yOf(value)), label: formatTick(value, scale.step) };
      });
    }

    function layoutBar(spec, frame) {
      var plot = frame.plot;
      var hidden = spec.hiddenSeries && typeof spec.hiddenSeries === 'object' ? spec.hiddenSeries : {};
      var allSeries = Array.isArray(spec.series) ? spec.series : [];
      var categories = (Array.isArray(spec.categories) ? spec.categories : []).map(function (c) {
        return String(c === null || c === undefined ? '' : c);
      });
      if (!categories.length) {
        var longest = 0;
        allSeries.forEach(function (s) {
          if (s && Array.isArray(s.data)) longest = Math.max(longest, s.data.length);
        });
        for (var i = 0; i < longest; i++) categories.push(String(i + 1));
      }
      var series = [];
      allSeries.forEach(function (s, idx) {
        if (!s) return;
        var key = seriesKey(s, idx);
        if (hidden[key]) return;
        series.push({ source: s, index: idx, key: key, name: key, color: s.color || colorOf(idx) });
      });
      var values = [];
      series.forEach(function (s) {
        (Array.isArray(s.source.data) ? s.source.data : []).forEach(function (raw) {
          var n = finite(raw);
          if (n !== null) values.push(n);
        });
      });
      var refs = (Array.isArray(spec.ref_lines) ? spec.ref_lines : []).filter(Boolean);
      refs.forEach(function (ref) {
        var n = finite(ref.value);
        if (n !== null) values.push(n);
      });
      var lo = values.length ? values[0] : 0;
      var hi = values.length ? values[0] : 1;
      values.forEach(function (v) {
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      });
      var scale = niceScale(lo, hi, 5, true);
      var yMin = finite(spec.y_min);
      var yMax = finite(spec.y_max);
      if (yMin !== null || yMax !== null) {
        var lo2 = yMin !== null ? yMin : scale.min;
        var hi2 = yMax !== null ? yMax : scale.max;
        if (!(hi2 > lo2)) hi2 = lo2 + 1;
        var step2 = niceNum((hi2 - lo2) / 5, true);
        var ticks2 = [];
        for (var t = lo2, guard = 0; t <= hi2 + step2 * 1e-9 && guard < 24; t += step2, guard++) {
          ticks2.push(Number(t.toFixed(6)));
        }
        if (ticks2.length < 2) ticks2 = [lo2, hi2];
        scale = { min: lo2, max: hi2, step: step2, ticks: ticks2, decimals: decimalsForStep(step2) };
      }
      function yOf(value) {
        return plot.y + plot.h - ((value - scale.min) / (scale.max - scale.min)) * plot.h;
      }
      var count = categories.length;
      var bands = plot.w / Math.max(1, count);
      var slotCount = Math.max(1, series.length);
      var inner = bands * 0.72;
      var slot = inner / slotCount;
      var barW = Math.max(3, Math.min(36, slot * 0.82));
      var zeroY = clamp(yOf(clamp(0, scale.min, scale.max)), plot.y, plot.y + plot.h);
      var bars = [];
      series.forEach(function (s, si) {
        for (var ci = 0; ci < count; ci++) {
          var raw = Array.isArray(s.source.data) ? s.source.data[ci] : null;
          var value = finite(raw);
          if (value === null) continue;
          var yv = clamp(yOf(value), plot.y, plot.y + plot.h);
          var centre = plot.x + bands * ci + bands / 2 + (si - (series.length - 1) / 2) * slot;
          var x = clamp(centre - barW / 2, plot.x, plot.x + plot.w - barW);
          var top = Math.min(yv, zeroY);
          var h = Math.abs(zeroY - yv);
          bars.push({
            x: r2(x), y: r2(clamp(top, plot.y, plot.y + plot.h)),
            w: r2(barW), h: r2(clamp(h, 0, plot.h)),
            value: value, catIndex: ci, seriesIndex: s.index, seriesName: s.name,
            category: categories[ci], color: s.color,
            tip: categories[ci] + ' · ' + s.name + ': ' + formatNumber(value, scale.decimals) + (spec.unit || '')
          });
        }
      });
      var xLabels = categories.map(function (text, ci) {
        return {
          text: clipText(text, 14), x: r2(plot.x + bands * ci + bands / 2),
          y: r2(plot.y + plot.h + 20), anchor: 'middle'
        };
      });
      var refLines = refs.map(function (ref) {
        var value = finite(ref.value);
        if (value === null) return null;
        return {
          value: value, y: r2(clamp(yOf(value), plot.y, plot.y + plot.h)),
          label: ref.label === undefined || ref.label === null ? '' : String(ref.label),
          tone: ref.tone || 'warn'
        };
      }).filter(Boolean);
      var legend = [];
      allSeries.forEach(function (s, idx) {
        if (!s) return;
        var key = seriesKey(s, idx);
        legend.push({ name: key, key: key, color: s.color || colorOf(idx), hidden: !!hidden[key] });
      });
      return {
        kind: 'bar', width: frame.width, height: frame.height, pad: frame.pad, plot: plot,
        title: spec.title || '', categories: categories, bars: bars, xLabels: xLabels,
        yAxis: { min: scale.min, max: scale.max, step: scale.step, decimals: scale.decimals,
          ticks: ticksWithY(scale, yOf), label: spec.y_label || '', unit: spec.unit || '' },
        refLines: refLines, legend: legend, unit: spec.unit || ''
      };
    }

    function layoutLine(spec, frame) {
      var plot = frame.plot;
      var hidden = spec.hiddenSeries && typeof spec.hiddenSeries === 'object' ? spec.hiddenSeries : {};
      var allSeries = Array.isArray(spec.series) ? spec.series : [];
      var xs = Array.isArray(spec.x) ? spec.x : [];
      var numericX = xs.length > 0 && xs.every(function (v) { return finite(v) !== null; });
      if (!xs.length) {
        var longest = 0;
        allSeries.forEach(function (s) {
          if (s && Array.isArray(s.data)) longest = Math.max(longest, s.data.length);
        });
        for (var i = 0; i < longest; i++) xs.push(i + 1);
      }
      var categories = xs.map(function (v) { return String(v === null || v === undefined ? '' : v); });
      var series = [];
      allSeries.forEach(function (s, idx) {
        if (!s) return;
        var key = seriesKey(s, idx);
        if (hidden[key]) return;
        series.push({ source: s, index: idx, key: key, name: key, color: s.color || colorOf(idx), dashed: !!s.dashed });
      });
      var values = [];
      series.forEach(function (s) {
        (Array.isArray(s.source.data) ? s.source.data : []).forEach(function (raw) {
          var n = finite(raw);
          if (n !== null) values.push(n);
        });
      });
      var refs = (Array.isArray(spec.ref_lines) ? spec.ref_lines : []).filter(Boolean);
      refs.forEach(function (ref) {
        var n = finite(ref.value);
        if (n !== null) values.push(n);
      });
      var lo = values.length ? values[0] : 0;
      var hi = values.length ? values[0] : 1;
      values.forEach(function (v) {
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      });
      var scale = niceScale(lo, hi, 5, true);
      var yMin = finite(spec.y_min);
      var yMax = finite(spec.y_max);
      if (yMin !== null || yMax !== null) {
        scale.min = yMin !== null ? yMin : scale.min;
        scale.max = yMax !== null ? yMax : scale.max;
        if (!(scale.max > scale.min)) scale.max = scale.min + 1;
        scale.ticks = scale.ticks.filter(function (v) {
          return v >= scale.min - EPS && v <= scale.max + EPS;
        });
        if (scale.ticks.length < 2) scale.ticks = [scale.min, scale.max];
      }
      function yOf(value) {
        return plot.y + plot.h - ((value - scale.min) / (scale.max - scale.min)) * plot.h;
      }
      var xNums = numericX ? xs.map(function (v) { return finite(v); }) : null;
      var xMin = 0;
      var xMax = 1;
      if (numericX) {
        xMin = xNums[0];
        xMax = xNums[0];
        xNums.forEach(function (v) {
          if (v < xMin) xMin = v;
          if (v > xMax) xMax = v;
        });
        if (!(xMax > xMin)) {
          var base = Math.abs(xMin) > EPS ? Math.abs(xMin) : 1;
          xMin -= base * 0.5;
          xMax += base * 0.5;
        }
      }
      function xOf(index) {
        if (!numericX) {
          return categories.length <= 1
            ? plot.x + plot.w / 2
            : plot.x + (index / (categories.length - 1)) * plot.w;
        }
        return plot.x + ((xNums[index] - xMin) / (xMax - xMin)) * plot.w;
      }
      var lines = [];
      var points = [];
      series.forEach(function (s) {
        var segments = [];
        var current = [];
        var data = Array.isArray(s.source.data) ? s.source.data : [];
        for (var i = 0; i < data.length && i < categories.length; i++) {
          var value = finite(data[i]);
          if (value === null) {
            if (current.length) segments.push(current);
            current = [];
            continue;
          }
          var point = {
            x: r2(clamp(xOf(i), plot.x, plot.x + plot.w)),
            y: r2(clamp(yOf(value), plot.y, plot.y + plot.h)),
            value: value, xLabel: categories[i], catIndex: i,
            seriesIndex: s.index, seriesName: s.name, color: s.color,
            tip: categories[i] + ' · ' + s.name + ': ' + formatNumber(value, scale.decimals) + (spec.unit || '')
          };
          current.push(point);
          points.push(point);
        }
        if (current.length) segments.push(current);
        var d = segments.map(function (seg) {
          return seg.map(function (p, i) { return (i === 0 ? 'M' : 'L') + p.x + ' ' + p.y; }).join(' ');
        }).join(' ');
        lines.push({
          name: s.name, key: s.key, seriesIndex: s.index, color: s.color,
          dashed: s.dashed, d: d, segments: segments
        });
      });
      var xLabels = [];
      if (numericX) {
        var xScale = niceScale(xMin, xMax, 4, false);
        xLabels = xScale.ticks.map(function (v) {
          return {
            text: formatTick(v, xScale.step),
            x: r2(clamp(plot.x + ((v - xMin) / (xMax - xMin)) * plot.w, plot.x, plot.x + plot.w)),
            y: r2(plot.y + plot.h + 20), anchor: 'middle'
          };
        });
      } else {
        var every = categories.length > 10 ? Math.ceil(categories.length / 8) : 1;
        categories.forEach(function (text, ci) {
          if (ci % every !== 0 && ci !== categories.length - 1) return;
          xLabels.push({
            text: clipText(text, 12), x: r2(xOf(ci)),
            y: r2(plot.y + plot.h + 20), anchor: 'middle'
          });
        });
      }
      var refLines = refs.map(function (ref) {
        var value = finite(ref.value);
        if (value === null) return null;
        return {
          value: value, y: r2(clamp(yOf(value), plot.y, plot.y + plot.h)),
          label: ref.label === undefined || ref.label === null ? '' : String(ref.label),
          tone: ref.tone || 'warn'
        };
      }).filter(Boolean);
      var legend = [];
      allSeries.forEach(function (s, idx) {
        if (!s) return;
        var key = seriesKey(s, idx);
        legend.push({ name: key, key: key, color: s.color || colorOf(idx), hidden: !!hidden[key] });
      });
      return {
        kind: 'line', width: frame.width, height: frame.height, pad: frame.pad, plot: plot,
        title: spec.title || '', categories: categories, lines: lines, points: points,
        xLabels: xLabels,
        yAxis: { min: scale.min, max: scale.max, step: scale.step, decimals: scale.decimals,
          ticks: ticksWithY(scale, yOf), label: spec.y_label || '', unit: spec.unit || '' },
        refLines: refLines, legend: legend, unit: spec.unit || ''
      };
    }

    function paretoFrontier(points, mode) {
      if (!mode || mode === 'false') return [];
      var list = points.slice();
      var out = [];
      var best = 0;
      if (mode === 'max_y_min_x') {
        list.sort(function (a, b) { return a.x - b.x || b.y - a.y; });
        best = -Infinity;
        list.forEach(function (p) {
          if (p.y > best + EPS) { out.push(p); best = p.y; }
        });
        return out;
      }
      if (mode === 'max_xy') {
        list.sort(function (a, b) { return b.x - a.x || b.y - a.y; });
        best = -Infinity;
        list.forEach(function (p) {
          if (p.y > best + EPS) { out.push(p); best = p.y; }
        });
        return out.reverse();
      }
      if (mode === 'min_xy') {
        list.sort(function (a, b) { return a.x - b.x || a.y - b.y; });
        best = Infinity;
        list.forEach(function (p) {
          if (p.y < best - EPS) { out.push(p); best = p.y; }
        });
        return out;
      }
      return [];
    }

    function layoutScatter(spec, frame) {
      var plot = frame.plot;
      var rawPoints = Array.isArray(spec.points) ? spec.points : [];
      var points = [];
      var sizeValues = [];
      rawPoints.forEach(function (p, index) {
        if (!p) return;
        var x = finite(p.x);
        var y = finite(p.y);
        if (x === null || y === null) return;
        var size = finite(p.size);
        if (size !== null) sizeValues.push(size);
        points.push({ source: p, sourceIndex: index, x: x, y: y, size: size });
      });
      var xs = points.map(function (p) { return p.x; });
      var ys = points.map(function (p) { return p.y; });
      var xMin = xs.length ? Math.min.apply(null, xs) : 0;
      var xMax = xs.length ? Math.max.apply(null, xs) : 1;
      var yMin = ys.length ? Math.min.apply(null, ys) : 0;
      var yMax = ys.length ? Math.max.apply(null, ys) : 1;
      if (xMax - xMin < EPS) {
        var bx = Math.abs(xMin) > EPS ? Math.abs(xMin) * 0.1 : 1;
        xMin -= bx;
        xMax += bx;
      }
      if (yMax - yMin < EPS) {
        var by = Math.abs(yMin) > EPS ? Math.abs(yMin) * 0.1 : 1;
        yMin -= by;
        yMax += by;
      }
      var xPad = (xMax - xMin) * 0.08;
      var yPad = (yMax - yMin) * 0.08;
      var xScale = niceScale(finite(spec.x_min) !== null ? spec.x_min : xMin - xPad,
        finite(spec.x_max) !== null ? spec.x_max : xMax + xPad, 4, false);
      var yScale = niceScale(finite(spec.y_min) !== null ? spec.y_min : yMin - yPad,
        finite(spec.y_max) !== null ? spec.y_max : yMax + yPad, 5, false);
      function xOf(v) {
        return plot.x + ((v - xScale.min) / (xScale.max - xScale.min)) * plot.w;
      }
      function yOf(v) {
        return plot.y + plot.h - ((v - yScale.min) / (yScale.max - yScale.min)) * plot.h;
      }
      var sizeMin = sizeValues.length ? Math.min.apply(null, sizeValues) : 0;
      var sizeMax = sizeValues.length ? Math.max.apply(null, sizeValues) : 1;
      var hidden = spec.hiddenSeries && typeof spec.hiddenSeries === 'object' ? spec.hiddenSeries : {};
      var groups = [];
      var out = [];
      points.forEach(function (p) {
        var group = p.source.group === undefined || p.source.group === null ? '' : String(p.source.group);
        if (group && groups.indexOf(group) < 0) groups.push(group);
        var groupIndex = group ? groups.indexOf(group) : 0;
        if (group && hidden[group]) return;
        var radius = 6;
        if (p.size !== null && sizeValues.length) {
          var t = sizeMax - sizeMin < EPS ? 0.5 : (p.size - sizeMin) / (sizeMax - sizeMin);
          radius = 5 + t * 11;
        }
        out.push({
          index: p.sourceIndex,
          label: p.source.label === undefined || p.source.label === null ? '' : String(p.source.label),
          x: r2(clamp(xOf(p.x), plot.x, plot.x + plot.w)),
          y: r2(clamp(yOf(p.y), plot.y, plot.y + plot.h)),
          r: r2(radius),
          value: p.y,
          xValue: p.x,
          group: group,
          groupIndex: groupIndex,
          color: p.source.highlight ? 'var(--warn)' : colorOf(groupIndex),
          onFrontier: false,
          tip: (p.source.label === undefined || p.source.label === null ? '' : String(p.source.label))
            + ': ' + (spec.x_label || 'x') + ' ' + formatNumber(p.x, 2)
            + ', ' + (spec.y_label || 'y') + ' ' + formatNumber(p.y, 2)
        });
      });
      var frontier = paretoFrontier(out.map(function (p) {
        return { ref: p, x: p.xValue, y: p.value };
      }), spec.pareto || false);
      var frontierRefs = frontier.map(function (item) { return item.ref; });
      frontierRefs.forEach(function (p) { p.onFrontier = true; });
      var paretoPath = frontierRefs.length
        ? frontierRefs.map(function (p, i) { return (i === 0 ? 'M' : 'L') + p.x + ' ' + p.y; }).join(' ')
        : '';
      var placed = [];
      var offsets = [[9, -9], [9, 15], [-9, -9], [-9, 15], [0, -17], [0, 21]];
      out.forEach(function (p) {
        var width = Math.max(18, textWidth(p.label) + 4);
        var chosen = offsets[0];
        for (var oi = 0; oi < offsets.length; oi++) {
          var ox = offsets[oi][0];
          var oy = offsets[oi][1];
          var lx = clamp(p.x + ox, plot.x + 2, plot.x + plot.w - width - 2);
          var ly = clamp(p.y + oy, plot.y + 12, plot.y + plot.h - 4);
          var hit = false;
          for (var pi = 0; pi < placed.length; pi++) {
            var q = placed[pi];
            if (Math.abs(q.x - lx) < (q.w + width) / 2 && Math.abs(q.y - ly) < 14) { hit = true; break; }
          }
          if (!hit) {
            chosen = [lx, ly, width];
            break;
          }
          if (oi === offsets.length - 1) chosen = [lx, ly, width];
        }
        p.labelX = r2(clamp(chosen[0], plot.x + 2, plot.x + plot.w - width - 2));
        p.labelY = r2(clamp(chosen[1], plot.y + 12, plot.y + plot.h - 4));
        p.labelAnchor = p.labelX >= p.x ? 'start' : 'end';
        placed.push({ x: p.labelX, y: p.labelY, w: width });
      });
      var xLabels = (xScale.ticks || []).map(function (v) {
        return {
          text: formatTick(v, xScale.step),
          x: r2(clamp(xOf(v), plot.x, plot.x + plot.w)),
          y: r2(plot.y + plot.h + 20), anchor: 'middle'
        };
      });
      var legend = groups.map(function (group, idx) {
        return { name: group, key: group, color: colorOf(idx), hidden: !!hidden[group] };
      });
      return {
        kind: 'scatter', width: frame.width, height: frame.height, pad: frame.pad, plot: plot,
        title: spec.title || '', points: out, paretoPath: paretoPath, frontier: frontierRefs,
        xLabels: xLabels,
        xAxis: { min: xScale.min, max: xScale.max, step: xScale.step, decimals: xScale.decimals,
          ticks: (xScale.ticks || []).map(function (v) {
            return { value: v, x: r2(clamp(xOf(v), plot.x, plot.x + plot.w)), label: formatTick(v, xScale.step) };
          }), label: spec.x_label || '', unit: spec.x_unit || '' },
        yAxis: { min: yScale.min, max: yScale.max, step: yScale.step, decimals: yScale.decimals,
          ticks: ticksWithY(yScale, yOf), label: spec.y_label || '', unit: spec.y_unit || '' },
        legend: legend
      };
    }

    function detailAt(details, row, col) {
      if (!details) return null;
      if (Array.isArray(details)) {
        var line = details[row];
        if (!Array.isArray(line)) return null;
        var cell = line[col];
        return cell && typeof cell === 'object' ? cell : null;
      }
      if (typeof details === 'object') {
        return details[row + ',' + col] || details[row + ':' + col] || null;
      }
      return null;
    }

    function layoutHeatmap(spec, frame) {
      var plot = frame.plot;
      var xLabelsIn = (Array.isArray(spec.x_labels) ? spec.x_labels : []).map(String);
      var yLabelsIn = (Array.isArray(spec.y_labels) ? spec.y_labels : []).map(String);
      var source = Array.isArray(spec.values) ? spec.values : (Array.isArray(spec.matrix) ? spec.matrix : []);
      var rows = Math.max(yLabelsIn.length, source.length);
      var cols = xLabelsIn.length;
      source.forEach(function (line) {
        if (Array.isArray(line)) cols = Math.max(cols, line.length);
      });
      (Array.isArray(spec.cells) ? spec.cells : []).forEach(function (cell) {
        if (!cell) return;
        var r = finite(cell.row);
        var c = finite(cell.col);
        if (r === null || c === null) return;
        rows = Math.max(rows, Math.round(r) + 1);
        cols = Math.max(cols, Math.round(c) + 1);
      });
      while (xLabelsIn.length < cols) xLabelsIn.push(String(xLabelsIn.length + 1));
      while (yLabelsIn.length < rows) yLabelsIn.push(String(yLabelsIn.length + 1));
      var grid = [];
      var values = [];
      for (var ri = 0; ri < rows; ri++) {
        grid.push([]);
        for (var ci = 0; ci < cols; ci++) {
          var raw = Array.isArray(source[ri]) ? source[ri][ci] : null;
          var value = finite(raw);
          grid[ri].push(value);
          if (value !== null) values.push(value);
        }
      }
      var sparse = Array.isArray(spec.cells) ? spec.cells : [];
      sparse.forEach(function (cell, index) {
        if (!cell) return;
        var r = finite(cell.row);
        var c = finite(cell.col);
        var v = finite(cell.value);
        if (r === null || c === null) return;
        var ri = Math.round(r);
        var ci = Math.round(c);
        if (ri < 0 || ci < 0 || ri >= rows || ci >= cols) return;
        grid[ri][ci] = v;
        if (v !== null) values.push(v);
      });
      var min = finite(spec.min);
      var max = finite(spec.max);
      if (min === null) min = values.length ? Math.min.apply(null, values) : 0;
      if (max === null) max = values.length ? Math.max.apply(null, values) : 1;
      if (!(max > min)) {
        var base = Math.abs(min) > EPS ? Math.abs(min) : 1;
        min -= base * 0.5;
        max += base * 0.5;
      }
      var mode = spec.scale_mode || 'max_good';
      var decimals = finite(spec.decimals);
      decimals = decimals === null ? (max - min < 10 ? 2 : (max - min < 100 ? 1 : 0)) : Math.round(decimals);
      var cw = plot.w / Math.max(1, cols);
      var ch = plot.h / Math.max(1, rows);
      var cells = [];
      for (var y = 0; y < rows; y++) {
        for (var x = 0; x < cols; x++) {
          var val = grid[y][x];
          var norm = val === null ? 0 : clamp((val - min) / (max - min), 0, 1);
          var alpha;
          if (mode === 'min_good') alpha = 0.10 + 0.82 * (1 - norm);
          else if (mode === 'neutral') alpha = 0.10 + 0.82 * (1 - Math.abs(norm - 0.5) * 2);
          else alpha = 0.10 + 0.82 * norm;
          var tone = 'mid';
          if (mode === 'max_good') tone = norm >= 0.66 ? 'good' : (norm <= 0.33 ? 'bad' : 'mid');
          else if (mode === 'min_good') tone = norm <= 0.33 ? 'good' : (norm >= 0.66 ? 'bad' : 'mid');
          else tone = Math.abs(norm - 0.5) < 0.2 ? 'mid' : 'strong';
          var detail = detailAt(spec.cell_details, y, x);
          var sparseCell = null;
          for (var si = 0; si < sparse.length; si++) {
            var sc = sparse[si];
            if (!sc) continue;
            var sr = finite(sc.row);
            var scx = finite(sc.col);
            if (sr === null || scx === null) continue;
            if (Math.round(sr) === y && Math.round(scx) === x) {
              sparseCell = sc;
              break;
            }
          }
          cells.push({
            x: r2(clamp(plot.x + x * cw, plot.x, plot.x + plot.w)),
            y: r2(clamp(plot.y + y * ch, plot.y, plot.y + plot.h)),
            w: r2(Math.max(1, cw - 2)),
            h: r2(Math.max(1, ch - 2)),
            row: y, col: x, value: val,
            text: val === null ? '' : formatNumber(val, decimals),
            norm: r2(norm), alpha: r2(alpha), tone: tone,
            xLabel: xLabelsIn[x], yLabel: yLabelsIn[y],
            sparseIndex: sparseCell ? sparse.indexOf(sparseCell) : null,
            summary: (detail && detail.summary) || (sparseCell && sparseCell.summary) || '',
            details: (detail && detail.details) || (sparseCell && sparseCell.details) || '',
            files: (detail && detail.files) || (sparseCell && sparseCell.files) || [],
            tip: yLabelsIn[y] + ' × ' + xLabelsIn[x] + ': '
              + (val === null ? '—' : formatNumber(val, decimals) + (spec.unit || ''))
          });
        }
      }
      var xLabels = xLabelsIn.map(function (text, ci) {
        return {
          text: clipText(text, 12), x: r2(plot.x + cw * ci + cw / 2),
          y: r2(plot.y + plot.h + 20), anchor: 'middle'
        };
      });
      var yLabels = yLabelsIn.map(function (text, ri) {
        return {
          text: clipText(text, 14), x: r2(plot.x - 10),
          y: r2(plot.y + ch * ri + ch / 2 + 4), anchor: 'end'
        };
      });
      return {
        kind: 'heatmap', width: frame.width, height: frame.height, pad: frame.pad, plot: plot,
        title: spec.title || '', cells: cells, rows: rows, cols: cols,
        xLabels: xLabels, yLabels: yLabels,
        scale: { min: min, max: max, mode: mode, unit: spec.unit || '' },
        scaleLabel: formatNumber(min, decimals) + ' \u2192 ' + formatNumber(max, decimals),
        legend: []
      };
    }

    function layoutChart(spec) {
      var src = spec && typeof spec === 'object' ? spec : {};
      var kind = chartKind(src);
      if (['bar', 'line', 'scatter', 'heatmap'].indexOf(kind) < 0) kind = 'bar';
      var width = finite(src.width);
      width = width === null ? 720 : Math.max(360, Math.min(1200, Math.round(width)));
      var height = finite(src.height);
      if (height === null) {
        height = kind === 'heatmap' ? 320 : (kind === 'bar' ? 340 : 360);
        if (kind === 'heatmap' && Array.isArray(src.y_labels)) {
          height = Math.max(260, Math.min(520, 120 + src.y_labels.length * 34));
        }
      }
      height = Math.max(220, Math.min(720, Math.round(height)));
      var pad = padOf(src, kind);
      var frame = { width: width, height: height, pad: pad, plot: plotOf(width, height, pad) };
      if (kind === 'line') return layoutLine(src, frame);
      if (kind === 'scatter') return layoutScatter(src, frame);
      if (kind === 'heatmap') return layoutHeatmap(src, frame);
      return layoutBar(src, frame);
    }

    return {
      finite: finite,
      clamp: clamp,
      niceNum: niceNum,
      niceScale: niceScale,
      formatTick: formatTick,
      formatNumber: formatNumber,
      chartKind: chartKind,
      layoutChart: layoutChart,
      layoutBar: layoutBar,
      layoutLine: layoutLine,
      layoutScatter: layoutScatter,
      layoutHeatmap: layoutHeatmap,
      paretoFrontier: paretoFrontier
    };
  })();
  (typeof globalThis !== 'undefined' ? globalThis : this).ChartCore = ChartCore;
  /* ==== VR_CHART_CORE_END ==== */
/* ==== VR_GRAPH_CORE_START ==== */
  /* 纯几何计算，不依赖 DOM；test_visual_reply.py 会把这段抽出来在 node vm 里跑。 */
  var GraphCore = (function () {
    'use strict';

    var GRAPH = {
      NW: 204,            // 节点宽度
      NH: 68,             // 节点高度
      GY: 16,             // 同列行距
      PAD: 34,            // 画布基础内边距
      MIN_GAP: 108,       // 相邻列最小间隙
      MAX_GAP: 230,       // 相邻列最大间隙
      LABEL_PAD: 36,      // 标签两侧预留
      FULL_W: 12,         // 全角字符估算宽度
      ASCII_W: 7,         // ASCII 字符估算宽度
      LANE_GAP: 34,       // Bypass 通道间距
      LABEL_MIN_DY: 24,   // 同间隙标签最小 Y 间距
      LABEL_H: 20,        // 标签胶囊高度
      CORNER: 10,         // 折线圆角半径
      PORT_SPAN: 0.62     // 顶/底接口在节点宽度上的分布比例
    };

    function num(v) { return Math.round(v * 100) / 100; }

    function estimateLabelWidth(text) {
      var s = text === null || text === undefined ? '' : String(text);
      var w = 0;
      for (var i = 0; i < s.length; i++) {
        var code = s.charCodeAt(i);
        if (code >= 0xd800 && code <= 0xdbff && i + 1 < s.length) {
          w += GRAPH.FULL_W;   // 代理对（emoji 等）按全角计
          i += 1;
        } else if (code > 0xff) {
          w += GRAPH.FULL_W;
        } else {
          w += GRAPH.ASCII_W;
        }
      }
      return w;
    }

    function computeLayers(nodes, edges) {
      var ids = [];
      var byId = {};
      (nodes || []).forEach(function (n) {
        if (!n || n.id === undefined || n.id === null) return;
        var id = String(n.id);
        if (Object.prototype.hasOwnProperty.call(byId, id)) return;
        byId[id] = n;
        ids.push(id);
      });
      var indeg = {};
      var adj = {};
      ids.forEach(function (id) { indeg[id] = 0; adj[id] = []; });
      (edges || []).forEach(function (e) {
        if (!e) return;
        var a = String(e.from);
        var b = String(e.to);
        if (a === b || !byId[a] || !byId[b]) return;
        adj[a].push(b);
        indeg[b] += 1;
      });

      var layerOf = {};
      var hasLayer = (nodes || []).some(function (n) {
        return n && n.layer !== undefined && n.layer !== null && n.layer !== '';
      });

      if (hasLayer) {
        (nodes || []).forEach(function (n) {
          if (!n || n.id === undefined || n.id === null) return;
          var v = Number(n.layer);
          layerOf[String(n.id)] = isFinite(v) ? v : 0;
        });
        return layerOf;
      }

      var deg = {};
      ids.forEach(function (id) { deg[id] = indeg[id]; });
      var queue = ids.filter(function (id) { return deg[id] === 0; });
      queue.forEach(function (id) { layerOf[id] = 0; });
      while (queue.length) {
        var cur = queue.shift();
        adj[cur].forEach(function (nxt) {
          var cand = (layerOf[cur] || 0) + 1;
          if (layerOf[nxt] === undefined || cand > layerOf[nxt]) layerOf[nxt] = cand;
          deg[nxt] -= 1;
          if (deg[nxt] === 0) queue.push(nxt);
        });
      }
      ids.forEach(function (id) { if (layerOf[id] === undefined) layerOf[id] = 0; });
      return layerOf;
    }

    /* 三次贝塞尔（相邻前向边）：源右中 → 目标左中 */
    function adjacentPath(a, b) {
      var x1 = a.x + a.w;
      var y1 = a.y + a.h / 2;
      var x2 = b.x;
      var y2 = b.y + b.h / 2;
      var dx = Math.max(40, Math.abs(x2 - x1) * 0.46);
      var c1 = [x1 + dx, y1];
      var c2 = [x2 - dx, y2];
      return {
        d: 'M' + num(x1) + ',' + num(y1) +
           ' C' + num(c1[0]) + ',' + num(c1[1]) + ' ' + num(c2[0]) + ',' + num(c2[1]) +
           ' ' + num(x2) + ',' + num(y2),
        pts: [[x1, y1], c1, c2, [x2, y2]],
        x1: x1, y1: y1, x2: x2, y2: y2
      };
    }

    /* 圆角折线（Bypass 通道）：源顶/底 → 水平轨道 → 目标顶/底 */
    function bypassPath(sx, sy, tx, ty, laneY, up) {
      var hLen = Math.abs(tx - sx);
      var vRoom = up ? Math.min(sy, ty) - laneY : laneY - Math.max(sy, ty);
      var r = Math.min(GRAPH.CORNER, hLen / 2, Math.max(0, vRoom / 2));
      if (r < 0.5) r = 0;
      var dir = tx >= sx ? 1 : -1;
      var pts = [[sx, sy]];
      var d = 'M' + num(sx) + ',' + num(sy);
      var bend = up ? laneY + r : laneY - r;

      if (r > 0) {
        d += ' L' + num(sx) + ',' + num(bend);
        pts.push([sx, bend]);
        d += ' Q' + num(sx) + ',' + num(laneY) + ' ' + num(sx + dir * r) + ',' + num(laneY);
        pts.push([sx, laneY], [sx + dir * r, laneY]);
        d += ' L' + num(tx - dir * r) + ',' + num(laneY);
        pts.push([tx - dir * r, laneY]);
        d += ' Q' + num(tx) + ',' + num(laneY) + ' ' + num(tx) + ',' + num(bend);
        pts.push([tx, laneY], [tx, bend]);
      } else {
        d += ' L' + num(sx) + ',' + num(laneY) + ' L' + num(tx) + ',' + num(laneY);
        pts.push([sx, laneY], [tx, laneY]);
      }
      d += ' L' + num(tx) + ',' + num(ty);
      pts.push([tx, ty]);
      return { d: d, pts: pts };
    }

    function layoutGraph(nodes, edges) {
      var NW = GRAPH.NW;
      var NH = GRAPH.NH;
      var GY = GRAPH.GY;
      var PAD = GRAPH.PAD;

      var list = [];
      var byId = {};
      (nodes || []).forEach(function (n) {
        if (!n || n.id === undefined || n.id === null) return;
        var id = String(n.id);
        if (Object.prototype.hasOwnProperty.call(byId, id)) return;
        byId[id] = n;
        list.push(n);
      });

      var links = [];
      (edges || []).forEach(function (e) {
        if (!e) return;
        var a = String(e.from);
        var b = String(e.to);
        if (!Object.prototype.hasOwnProperty.call(byId, a)) return;
        if (!Object.prototype.hasOwnProperty.call(byId, b)) return;
        links.push({
          from: a,
          to: b,
          label: e.label === undefined || e.label === null ? '' : String(e.label)
        });
      });
      links.forEach(function (e, i) { e.idx = i; });

      var empty = {
        width: PAD * 2, height: PAD * 2, nw: NW, nh: NH,
        padTop: PAD, padBottom: PAD, gaps: [], colX: [],
        lanes: { top: [], bottom: [] }, nodes: [], edges: []
      };
      if (!list.length) return empty;

      /* ---- 1. 分层 → 列 ---- */
      var layerOf = computeLayers(list, links);
      var byLayer = {};
      var layerKeys = [];
      list.forEach(function (n) {
        var L = Number(layerOf[String(n.id)]);
        if (!isFinite(L)) L = 0;
        if (!byLayer[L]) { byLayer[L] = []; layerKeys.push(L); }
        byLayer[L].push(n);
      });
      layerKeys.sort(function (a, b) { return a - b; });
      var columns = layerKeys.map(function (L) { return byLayer[L].slice(); });

      var colOf = {};
      columns.forEach(function (col, ci) {
        col.forEach(function (n) { colOf[String(n.id)] = ci; });
      });

      /* ---- 2. 同列 Barycenter 排序（顺向 + 反向各一轮） ---- */
      var rows = [];
      function rowMap(ci) {
        var map = {};
        columns[ci].forEach(function (n, i) { map[String(n.id)] = i; });
        return map;
      }
      columns.forEach(function (_col, ci) { rows[ci] = rowMap(ci); });

      function reorder(ci, side) {
        var col = columns[ci];
        if (col.length < 2) { rows[ci] = rowMap(ci); return; }
        var keyed = col.map(function (n, i) {
          var id = String(n.id);
          var acc = 0;
          var cnt = 0;
          links.forEach(function (e) {
            var other = side === 'up' ? (e.to === id ? e.from : null) : (e.from === id ? e.to : null);
            if (other === null) return;
            var oc = colOf[other];
            if (oc === undefined) return;
            if (side === 'up' ? oc >= ci : oc <= ci) return;
            var r = rows[oc] ? rows[oc][other] : undefined;
            acc += r === undefined ? 0 : r;
            cnt += 1;
          });
          return { node: n, idx: i, key: cnt ? acc / cnt : i, has: cnt > 0 };
        });
        keyed.sort(function (a, b) {
          if (a.key !== b.key) return a.key - b.key;
          if (a.has !== b.has) return a.has ? -1 : 1;
          return a.idx - b.idx;
        });
        columns[ci] = keyed.map(function (k) { return k.node; });
        rows[ci] = rowMap(ci);
      }
      for (var up = 1; up < columns.length; up++) reorder(up, 'up');
      for (var down = columns.length - 2; down >= 0; down--) reorder(down, 'down');

      /* ---- 3. 动态列间距：按相邻前向边的标签宽度算 ---- */
      var gaps = [];
      for (var gi = 0; gi < columns.length - 1; gi++) {
        var maxPx = 0;
        links.forEach(function (e) {
          if (colOf[e.from] !== gi || colOf[e.to] !== gi + 1 || !e.label) return;
          maxPx = Math.max(maxPx, estimateLabelWidth(e.label));
        });
        gaps.push(Math.max(GRAPH.MIN_GAP, Math.min(GRAPH.MAX_GAP, maxPx + GRAPH.LABEL_PAD)));
      }
      var colX = [PAD];
      for (var xi = 1; xi < columns.length; xi++) colX.push(colX[xi - 1] + NW + gaps[xi - 1]);

      /* ---- 4. 边分类：相邻前向 / 顶部通道 / 底部通道 ---- */
      var adjEdges = [];
      var topEdges = [];
      var bottomEdges = [];
      links.forEach(function (e) {
        var cf = colOf[e.from];
        var ct = colOf[e.to];
        if (cf === undefined || ct === undefined) return;
        if (e.from === e.to) { bottomEdges.push(e); return; }
        if (ct === cf + 1) { adjEdges.push(e); return; }
        if (ct > cf + 1) { topEdges.push(e); return; }
        bottomEdges.push(e);
      });
      topEdges.sort(function (a, b) {
        return (colOf[a.to] - colOf[a.from]) - (colOf[b.to] - colOf[b.from]);
      });
      bottomEdges.sort(function (a, b) {
        return (colOf[a.from] - colOf[a.to]) - (colOf[b.from] - colOf[b.to]);
      });

      /* ---- 5. 画布尺寸：通道数量决定上下留白 ---- */
      var maxRows = 1;
      columns.forEach(function (col) { maxRows = Math.max(maxRows, col.length); });
      var contentH = maxRows * NH + (maxRows - 1) * GY;
      var padTop = PAD + topEdges.length * GRAPH.LANE_GAP;
      var padBottom = PAD + bottomEdges.length * GRAPH.LANE_GAP;
      var width = colX[columns.length - 1] + NW + PAD;
      var height = padTop + contentH + padBottom;

      /* ---- 6. 节点坐标 ---- */
      var outNodes = [];
      var nodeById = {};
      columns.forEach(function (col, ci) {
        var colH = col.length * NH + (col.length - 1) * GY;
        var y0 = padTop + (contentH - colH) / 2;
        col.forEach(function (n, ri) {
          var rec = {
            id: String(n.id),
            x: num(colX[ci]),
            y: num(y0 + ri * (NH + GY)),
            w: NW,
            h: NH,
            col: ci,
            row: ri,
            source: n
          };
          nodeById[rec.id] = rec;
          outNodes.push(rec);
        });
      });

      /* ---- 7. 通道位置：顶部向上、底部向下递增外扩 ---- */
      var topLaneY = topEdges.map(function (_e, i) { return padTop - GRAPH.LANE_GAP * (i + 1); });
      var bottomLaneY = bottomEdges.map(function (_e, i) {
        return padTop + contentH + GRAPH.LANE_GAP * (i + 1);
      });

      /* ---- 8. 顶/底接口：同一节点多条边按序错开 X ---- */
      var portReq = {};
      function wantPort(id, side, key) {
        var rec = portReq[id] || (portReq[id] = { top: [], bottom: [] });
        rec[side].push(key);
      }
      topEdges.forEach(function (e) {
        wantPort(e.from, 'top', e.idx + ':from');
        wantPort(e.to, 'top', e.idx + ':to');
      });
      bottomEdges.forEach(function (e) {
        wantPort(e.from, 'bottom', e.idx + ':from');
        wantPort(e.to, 'bottom', e.idx + ':to');
      });

      var portPos = {};
      Object.keys(portReq).forEach(function (id) {
        var node = nodeById[id];
        if (!node) return;
        ['top', 'bottom'].forEach(function (side) {
          var arr = portReq[id][side];
          var span = node.w * GRAPH.PORT_SPAN;
          var start = node.x + (node.w - span) / 2;
          arr.forEach(function (key, i) {
            var px = arr.length <= 1 ? node.x + node.w / 2 : start + span * (i + 0.5) / arr.length;
            portPos[key] = {
              x: num(px),
              y: side === 'top' ? node.y : num(node.y + node.h),
              side: side
            };
          });
        });
      });

      /* ---- 9. 生成边几何 ---- */
      var outEdges = [];
      adjEdges.forEach(function (e) {
        var a = nodeById[e.from];
        var b = nodeById[e.to];
        if (!a || !b) return;
        var geo = adjacentPath(a, b);
        outEdges.push({
          from: e.from,
          to: e.to,
          label: e.label,
          kind: 'adj',
          colFrom: colOf[e.from],
          colTo: colOf[e.to],
          d: geo.d,
          pts: geo.pts,
          labelX: (geo.x1 + geo.x2) / 2,
          labelY: (geo.y1 + geo.y2) / 2,
          labelW: estimateLabelWidth(e.label)
        });
      });

      function pushBypass(e, kind, laneY, laneIdx) {
        var a = portPos[e.idx + ':from'];
        var b = portPos[e.idx + ':to'];
        if (!a || !b) return;
        var geo = bypassPath(a.x, a.y, b.x, b.y, laneY, kind === 'top');
        outEdges.push({
          from: e.from,
          to: e.to,
          label: e.label,
          kind: kind,
          laneIdx: laneIdx,
          laneY: laneY,
          colFrom: colOf[e.from],
          colTo: colOf[e.to],
          d: geo.d,
          pts: geo.pts,
          labelX: (a.x + b.x) / 2,
          labelY: laneY,
          labelW: estimateLabelWidth(e.label)
        });
      }
      topEdges.forEach(function (e, i) { pushBypass(e, 'top', topLaneY[i], i); });
      bottomEdges.forEach(function (e, i) { pushBypass(e, 'bottom', bottomLaneY[i], i); });

      /* ---- 10. 标签坐标：先夹进画布，再按间隙分组避让 ---- */
      outEdges.forEach(function (e) {
        var half = e.labelW / 2 + 10;   // 胶囊内边距 + 边框
        if (width - half < half) e.labelX = width / 2;
        else e.labelX = Math.min(Math.max(e.labelX, half), width - half);
      });

      var groups = {};
      outEdges.forEach(function (e) {
        if (e.kind !== 'adj' || !e.label) return;
        var key = e.colFrom + '>' + e.colTo;
        (groups[key] = groups[key] || []).push(e);
      });
      Object.keys(groups).forEach(function (key) {
        var arr = groups[key].slice().sort(function (a, b) { return a.labelY - b.labelY; });
        for (var i = 1; i < arr.length; i++) {
          if (arr[i].labelY - arr[i - 1].labelY < GRAPH.LABEL_MIN_DY) {
            arr[i].labelY = arr[i - 1].labelY + GRAPH.LABEL_MIN_DY;
          }
        }
        var halfH = GRAPH.LABEL_H / 2 + 2;
        var shift = 0;
        if (arr[arr.length - 1].labelY > height - halfH) shift = height - halfH - arr[arr.length - 1].labelY;
        if (arr[0].labelY + shift < halfH) shift = halfH - arr[0].labelY;
        if (shift) arr.forEach(function (e) { e.labelY += shift; });
      });

      outEdges.forEach(function (e) {
        e.labelX = num(e.labelX);
        e.labelY = num(e.labelY);
        if (e.laneY !== undefined) e.laneY = num(e.laneY);
      });

      return {
        width: num(width),
        height: num(height),
        nw: NW,
        nh: NH,
        padTop: num(padTop),
        padBottom: num(padBottom),
        gaps: gaps,
        colX: colX,
        lanes: { top: topLaneY, bottom: bottomLaneY },
        nodes: outNodes,
        edges: outEdges
      };
    }

    return {
      GRAPH: GRAPH,
      estimateLabelWidth: estimateLabelWidth,
      computeLayers: computeLayers,
      layoutGraph: layoutGraph
    };
  })();
  /* ==== VR_GRAPH_CORE_END ==== */

/* ==== VR_RAIL_CORE_START ==== */
  /* 纯数据变换，不依赖 DOM；test_visual_reply.py 会把这段抽出来在 node vm 里跑。 */
  var RailTreeCore = (function () {
    'use strict';

    function parseCreatedMs(session) {
      return Date.parse(session && (session.created_at || session.updated_at) || '') || 0;
    }

    /* 固定创建顺序：不读 updated_at / seq，会话收到新回复时位置不变。 */
    function compareSessionsFixed(a, b) {
      return (parseCreatedMs(b) - parseCreatedMs(a)) ||
        (Number(b.created_seq || 0) - Number(a.created_seq || 0)) ||
        String(b.id || '').localeCompare(String(a.id || ''));
    }

    function stripProjectPrefix(session) {
      if (!session) return '';
      var project = session.project;
      if (!session.custom_label && project) {
        var prefix = String(project) + ' · ';
        if (String(session.label || '').indexOf(prefix) === 0) {
          return String(session.label || '').slice(prefix.length);
        }
      }
      return session.label || session.id || '';
    }

    /* 最新 #N 永远排第一。 */
    function sortRepliesDesc(replies) {
      return (replies || []).slice().sort(function (a, b) {
        return (Number(b.seq || 0) - Number(a.seq || 0)) ||
          String(b.reply_id || '').localeCompare(String(a.reply_id || ''));
      });
    }

    function projectKeyOf(session) {
      return String(session.project || 'workspace').trim() || 'workspace';
    }

    function finite(value) {
      var n = Number(value);
      return isFinite(n) ? n : null;
    }

    /* 实时面板健康度：状态提示优先，其次按 TTL 窗口判定新鲜度。 */
    function computeBoardHealth(board, nowMs) {
      board = board || {};
      var epoch = Number(board.updated_epoch);
      var updatedMs = (epoch > 0 ? epoch * 1000 : Date.parse(board.updated_at || '')) || 0;
      var now = finite(nowMs) !== null ? Number(nowMs) : Date.now();
      var ageSec = updatedMs > 0 ? Math.max(0, Math.floor((now - updatedMs) / 1000)) : 0;
      var ttlRaw = Math.round(Number(board.ttl_sec || 0));
      var ttlSec = isFinite(ttlRaw) ? Math.max(0, ttlRaw) : 0;
      var hint = String(board.status_hint || '');
      var state;
      var label;
      if (hint === 'complete') {
        state = 'complete';
        label = 'DONE';
      } else if (hint === 'err') {
        state = 'err';
        label = 'ALERT';
      } else if (ttlSec > 0) {
        if (ageSec <= ttlSec) {
          state = 'live';
          label = 'LIVE';
        } else if (ageSec <= ttlSec * 2) {
          state = 'stale';
          label = 'STALE';
        } else {
          state = 'dead';
          label = 'OFFLINE';
        }
      } else if (hint === 'warn') {
        state = 'stale';
        label = 'WARN';
      } else {
        state = 'static';
        label = 'BOARD';
      }
      return {
        state: state,
        label: label,
        ageSec: ageSec,
        ttlSec: ttlSec,
        overdueSec: ttlSec > 0 ? Math.max(0, ageSec - ttlSec) : 0
      };
    }

    function formatAgeShort(ageSec) {
      var s = Math.max(0, Math.floor(Number(ageSec) || 0));
      if (s < 5) return '刚刚';
      if (s < 60) return s + 's前';
      if (s < 3600) return Math.floor(s / 60) + 'm前';
      return Math.floor(s / 3600) + 'h' + Math.floor((s % 3600) / 60) + 'm前';
    }

    function newestAnchor(group) {
      var rows = (group.boards || []).concat(group.sessions || []);
      if (!rows.length) return null;
      var best = rows[0];
      for (var i = 1; i < rows.length; i++) {
        if (compareSessionsFixed(rows[i], best) < 0) best = rows[i];
      }
      return best;
    }

    function buildRailTree(sessions, opts) {
      opts = opts || {};
      var filter = opts.filter || 'all';
      var unreadCountOf = opts.unreadCountOf || function () { return 0; };
      var nowMs = opts.nowMs;

      var filtered = (sessions || []).slice().filter(function (s) {
        if (!s) return false;
        if (filter === 'unread') return unreadCountOf(s) > 0;
        if (filter === 'pinned') return !!s.pinned;
        return true;
      });

      /* 省略 opts.boards 时行为与 v6 完全一致；面板只是叠加进来的第二类节点。 */
      var boardRows = (opts.boards || []).filter(function (b) {
        if (!b || !b.id) return false;
        if (filter === 'pinned') return !!b.pinned;
        if (filter === 'unread') {
          var state = computeBoardHealth(b, nowMs).state;
          return state === 'stale' || state === 'dead' || state === 'err';
        }
        return true;
      });
      boardRows.sort(compareSessionsFixed);

      var pinnedSessions = filtered.filter(function (s) { return !!s.pinned; });
      pinnedSessions.sort(compareSessionsFixed);
      var pinnedBoards = boardRows.filter(function (b) { return !!b.pinned; });

      var pinnedGroup = null;
      if (pinnedSessions.length || pinnedBoards.length) {
        var pinnedUnread = 0;
        pinnedSessions.forEach(function (s) { pinnedUnread += unreadCountOf(s); });
        pinnedGroup = {
          kind: 'pinned',
          key: '__pinned__',
          label: '置顶',
          sessions: pinnedSessions,
          boards: pinnedBoards,
          unreadTotal: pinnedUnread
        };
      }

      var groups = {};
      filtered.forEach(function (s) {
        if (s.pinned) return;
        var key = projectKeyOf(s);
        if (!groups[key]) groups[key] = [];
        groups[key].push(s);
      });
      var boardGroups = {};
      boardRows.forEach(function (b) {
        if (b.pinned) return;
        var key = projectKeyOf(b);
        if (!boardGroups[key]) boardGroups[key] = [];
        boardGroups[key].push(b);
      });

      var keys = {};
      Object.keys(groups).forEach(function (key) { keys[key] = true; });
      Object.keys(boardGroups).forEach(function (key) { keys[key] = true; });

      var projects = Object.keys(keys).map(function (key) {
        var rows = (groups[key] || []).slice().sort(compareSessionsFixed);
        var groupBoards = (boardGroups[key] || []).slice().sort(compareSessionsFixed);
        var newestCreatedMs = 0;
        var newestCreatedSeq = 0;
        var unreadTotal = 0;
        rows.forEach(function (s) {
          newestCreatedMs = Math.max(newestCreatedMs, parseCreatedMs(s));
          newestCreatedSeq = Math.max(newestCreatedSeq, Number(s.created_seq || 0));
          unreadTotal += unreadCountOf(s);
        });
        groupBoards.forEach(function (b) {
          newestCreatedMs = Math.max(newestCreatedMs, parseCreatedMs(b));
          newestCreatedSeq = Math.max(newestCreatedSeq, Number(b.created_seq || 0));
        });
        return {
          kind: 'project',
          key: key,
          label: key,
          sessions: rows,
          boards: groupBoards,
          newestCreatedMs: newestCreatedMs,
          newestCreatedSeq: newestCreatedSeq,
          unreadTotal: unreadTotal
        };
      });

      projects.sort(function (a, b) {
        return compareSessionsFixed(newestAnchor(a), newestAnchor(b)) ||
          a.key.localeCompare(b.key);
      });

      return {
        pinned: pinnedGroup,
        projects: projects,
        totalCount: filtered.length + boardRows.length
      };
    }

    /* 输入控件内不劫持快捷键：尊重正在输入的用户。 */
    function isEditableEventTarget(target) {
      if (!target || typeof target !== 'object') return false;
      if (target.isContentEditable) return true;
      var tag = String(target.tagName || '').toUpperCase();
      if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
      if (tag === 'INPUT') {
        var type = String(target.type || 'text').toLowerCase();
        return type !== 'button' && type !== 'submit' && type !== 'reset' &&
          type !== 'checkbox' && type !== 'radio';
      }
      if (typeof target.closest === 'function') {
        var ce = target.closest('[contenteditable=""], [contenteditable="true"]');
        if (ce) return true;
      }
      return false;
    }

    /* Ctrl+B / Cmd+B、Ctrl+\ / Cmd+\ 或单键 [（不含 Shift / Alt，输入框与组字期不拦截）。 */
    function isRailShortcut(ev) {
      if (!ev || ev.defaultPrevented || ev.repeat || ev.isComposing || ev.keyCode === 229) {
        return false;
      }
      if (isEditableEventTarget(ev.target)) return false;
      if (ev.altKey || ev.shiftKey) return false;
      var ctrl = Boolean(ev.ctrlKey);
      var meta = Boolean(ev.metaKey);
      var key = String(ev.key || '');
      var lowerKey = key.toLowerCase();
      var code = String(ev.code || '');
      if (ctrl !== meta) {
        return lowerKey === 'b' || code === 'KeyB' || key === '\\' || code === 'Backslash';
      }
      if (!ctrl && !meta) {
        return key === '[';
      }
      return false;
    }

    function resolveRailLayout(opts) {
      var isCompact = Boolean(opts && opts.isCompact);
      var desktopOpen = (opts ? opts.savedPref : null) !== '0';
      var open = isCompact ? Boolean(opts && opts.compactOpen) : desktopOpen;
      return {
        open: open,
        overlay: isCompact,
        desktopOpen: desktopOpen,
        showEdgeReopen: !open && !isCompact,
        showBackdrop: open && isCompact
      };
    }

    function transitionRailLayout(opts, action) {
      var cur = opts || {};
      var isCompact = Boolean(cur.isCompact);
      var curOpen = Boolean(cur.open);
      var savedPref = cur.savedPref !== undefined ? cur.savedPref : null;
      var nextCompact = isCompact;
      var nextOpen = curOpen;
      var persistPref = null;
      if (action === 'toggle') {
        nextOpen = !curOpen;
        persistPref = isCompact ? null : (nextOpen ? '1' : '0');
      } else if (action === 'open') {
        nextOpen = true;
        persistPref = isCompact ? null : '1';
      } else if (action === 'close') {
        nextOpen = false;
        persistPref = isCompact ? null : '0';
      } else if (action === 'viewport-compact') {
        nextCompact = true;
        nextOpen = false;
        persistPref = null;
      } else if (action === 'viewport-desktop') {
        nextCompact = false;
        nextOpen = savedPref !== '0';
        persistPref = null;
      }
      return {
        open: nextOpen,
        overlay: nextCompact,
        persistPref: persistPref,
        showEdgeReopen: !nextOpen && !nextCompact,
        showBackdrop: nextOpen && nextCompact
      };
    }

    function collectTreeGroups(tree) {
      var groups = [];
      if (tree && tree.pinned) groups.push(tree.pinned);
      if (tree && Array.isArray(tree.projects)) {
        for (var i = 0; i < tree.projects.length; i++) {
          if (tree.projects[i]) groups.push(tree.projects[i]);
        }
      }
      return groups;
    }

    function inspectTreeFoldState(tree, collapsedGroups, expandedSessions, activeSessionId) {
      var groups = collectTreeGroups(tree);
      var collapsed = collapsedGroups || {};
      var expanded = expandedSessions || {};
      var openGroups = 0;
      var openSessions = 0;
      for (var i = 0; i < groups.length; i++) {
        var g = groups[i];
        if (!collapsed[g.key]) {
          openGroups++;
          var sessions = Array.isArray(g.sessions) ? g.sessions : [];
          for (var j = 0; j < sessions.length; j++) {
            var sid = sessions[j] && sessions[j].id;
            if (!sid) continue;
            var hasExplicit = Object.prototype.hasOwnProperty.call(expanded, sid);
            if (hasExplicit ? Boolean(expanded[sid]) : activeSessionId === sid) openSessions++;
          }
        }
      }
      var groupCount = groups.length;
      var allCollapsed = groupCount > 0 && openGroups === 0;
      var nextAction = groupCount === 0 ? 'none' : (openGroups > 0 ? 'collapse' : 'expand');
      return {
        groupCount: groupCount,
        openGroups: openGroups,
        openSessions: openSessions,
        allCollapsed: allCollapsed,
        nextAction: nextAction
      };
    }

    function applyTreeFoldAll(tree, collapsedGroups, expandedSessions, action) {
      var nextCollapsed = Object.assign({}, collapsedGroups || {});
      var nextExpanded = Object.assign({}, expandedSessions || {});
      var groups = collectTreeGroups(tree);
      for (var i = 0; i < groups.length; i++) {
        var g = groups[i];
        if (action === 'collapse') {
          nextCollapsed[g.key] = true;
          var sessions = Array.isArray(g.sessions) ? g.sessions : [];
          for (var j = 0; j < sessions.length; j++) {
            if (sessions[j] && sessions[j].id) nextExpanded[sessions[j].id] = false;
          }
        } else if (action === 'expand') {
          delete nextCollapsed[g.key];
          var expSessions = Array.isArray(g.sessions) ? g.sessions : [];
          for (var k = 0; k < expSessions.length; k++) {
            if (expSessions[k] && expSessions[k].id) nextExpanded[expSessions[k].id] = false;
          }
        }
      }
      return {
        collapsedGroups: nextCollapsed,
        expandedSessions: nextExpanded
      };
    }

    return {
      parseCreatedMs: parseCreatedMs,
      compareSessionsFixed: compareSessionsFixed,
      stripProjectPrefix: stripProjectPrefix,
      buildRailTree: buildRailTree,
      sortRepliesDesc: sortRepliesDesc,
      computeBoardHealth: computeBoardHealth,
      formatAgeShort: formatAgeShort,
      isRailShortcut: isRailShortcut,
      resolveRailLayout: resolveRailLayout,
      transitionRailLayout: transitionRailLayout,
      inspectTreeFoldState: inspectTreeFoldState,
      applyTreeFoldAll: applyTreeFoldAll
    };
  })();
  (typeof globalThis !== 'undefined' ? globalThis : this).RailTreeCore = RailTreeCore;
  /* ==== VR_RAIL_CORE_END ==== */

  function renderGraph(pane, sec) {
    var nodes = (Array.isArray(sec.nodes) ? sec.nodes : []).filter(function (n) {
      return n && n.id !== undefined && n.id !== null;
    });
    var edges = Array.isArray(sec.edges) ? sec.edges : [];
    if (!nodes.length) return '';
    var g = GraphCore.layoutGraph(nodes, edges);
    var w = g.width;
    var h = g.height;

    var svg = '<svg class="graph-svg" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '">';
    svg += '<defs><marker id="vr-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">' +
      '<path class="g-arrow" d="M0,0 L10,5 L0,10 z"></path></marker></defs>';
    g.edges.forEach(function (e) {
      svg += '<path class="g-edge" data-from="' + escapeAttr(e.from) + '" data-to="' + escapeAttr(e.to) +
        '" data-kind="' + escapeAttr(e.kind) + '" d="' + e.d + '" marker-end="url(#vr-arrow)"></path>';
    });
    svg += '</svg>';

    var pills = g.edges.filter(function (e) { return e.label; }).map(function (e) {
      return '<span class="g-edge-pill" data-from="' + escapeAttr(e.from) + '" data-to="' + escapeAttr(e.to) +
        '" data-kind="' + escapeAttr(e.kind) + '"' +
        ' style="left:' + e.labelX + 'px;top:' + e.labelY + 'px"' +
        ' title="' + escapeAttr(e.from + ' → ' + e.to + '：' + e.label) + '">' +
        escapeHtml(e.label) + '</span>';
    }).join('');

    var cards = g.nodes.map(function (p) {
      var n = p.source;
      var status = n.status || 'info';
      var key = registerDrawer(pane, {
        kicker: '节点详情',
        title: n.label || String(n.id),
        tags: [n.tag, n.layer !== undefined && n.layer !== null ? 'layer ' + n.layer : ''].filter(Boolean),
        summary: n.summary || '',
        details: n.details || '',
        files: n.files || []
      });
      return '<div class="g-node" role="button" tabindex="0" data-node="' + escapeAttr(p.id) +
        '" data-status="' + escapeAttr(status) + '" data-drawer="' + key +
        '" style="left:' + p.x + 'px;top:' + p.y + 'px;width:' + p.w + 'px;height:' + p.h + 'px">' +
        '<span class="g-dot"></span>' +
        '<div class="g-label">' + escapeHtml(n.label || p.id) + '</div>' +
        (n.tag ? '<div class="g-tag">' + escapeHtml(n.tag) + '</div>' : '') +
        '</div>';
    }).join('');

    return '<div class="graph-block">' +
      '<div class="graph-tools">' +
      '<button type="button" class="graph-tool" data-gact="fit" title="缩放到容器宽度">适应</button>' +
      '<button type="button" class="graph-tool" data-gact="reset" title="恢复 100%">100%</button>' +
      '<button type="button" class="graph-tool" data-gact="out" title="缩小" aria-label="缩小">&#8722;</button>' +
      '<span class="graph-zoom" data-role="zoom">100%</span>' +
      '<button type="button" class="graph-tool" data-gact="in" title="放大" aria-label="放大">+</button>' +
      '</div>' +
      '<div class="graph-wrap" data-w="' + w + '" data-h="' + h + '" data-scale="1" data-mode="fit"' +
      ' data-edges="' + escapeAttr(JSON.stringify(edges)) + '">' +
      '<div class="graph-scale-box" style="width:' + w + 'px;height:' + h + 'px">' +
      '<div class="graph-inner" style="width:' + w + 'px;height:' + h + 'px">' + svg + cards +
      (pills ? '<div class="graph-labels">' + pills + '</div>' : '') +
      '</div></div></div>' +
      '<div class="graph-legend">' +
      '<span data-status="ok">正常</span><span data-status="warn">注意</span>' +
      '<span data-status="err">异常</span><span data-status="info">信息</span>' +
      '<span data-status="info" style="--info:var(--fg-muted)">点击节点看详情</span></div>' +
      '</div>';
  }

  function renderComparison(pane, sec) {
    var items = Array.isArray(sec.items) ? sec.items : [];
    if (!items.length) return '';
    var dims = [];
    items.forEach(function (it) {
      Object.keys(it.scores || {}).forEach(function (k) {
        if (dims.indexOf(k) < 0) dims.push(k);
      });
    });

    function scoreBlock(it) {
      if (!dims.length) return '';
      return dims.map(function (dim) {
        var raw = it.scores ? it.scores[dim] : undefined;
        var val = Number(raw);
        if (!isFinite(val)) return '';
        var pct = Math.max(0, Math.min(100, (val / 5) * 100));
        return '<div class="cmp-score-row"><span>' + escapeHtml(dim) + '</span>' +
          '<span class="bar"><i style="width:' + pct + '%"></i></span><b>' + val + '</b></div>';
      }).join('');
    }

    function listBlock(kind, arr) {
      var list = Array.isArray(arr) ? arr.filter(Boolean) : [];
      if (!list.length) return '';
      return '<ul class="cmp-list ' + kind + '">' + list.map(function (x) {
        return '<li><span>' + escapeHtml(x) + '</span></li>';
      }).join('') + '</ul>';
    }

    return '<div class="cmp-grid">' + items.map(function (it) {
      var key = registerDrawer(pane, {
        kicker: '方案详情',
        title: it.name || '未命名方案',
        tags: [it.badge, it.recommended ? '推荐' : ''].filter(Boolean),
        summary: it.summary || '',
        details: it.details || '',
        files: it.files || []
      });
      return '<div class="cmp-card" data-recommended="' + (it.recommended ? 'true' : 'false') + '">' +
        '<div class="cmp-head"><span class="cmp-name">' + escapeHtml(it.name || '') + '</span>' +
        (it.badge ? '<span class="badge">' + escapeHtml(it.badge) + '</span>' : '') +
        (it.recommended ? '<span class="cmp-chip">推荐</span>' : '') + '</div>' +
        scoreBlock(it) + listBlock('pros', it.pros) + listBlock('cons', it.cons) +
        (it.summary ? '<div class="cmp-summary">' + escapeHtml(it.summary) + '</div>' : '') +
        '<div class="cmp-foot"><button type="button" class="ghost-btn" data-drawer="' + key + '">查看详情</button></div>' +
        '</div>';
    }).join('') + '</div>';
  }

  function renderBento(pane, sec) {
    var cards = Array.isArray(sec.cards) ? sec.cards : [];
    if (!cards.length) return '';
    return '<div class="bento">' + cards.map(function (c) {
      var span = Number(c.span) === 2 ? 2 : 1;
      var key = registerDrawer(pane, {
        kicker: '卡片详情',
        title: c.title || '未命名卡片',
        tags: [c.tag, c.tone].filter(Boolean),
        summary: c.summary || '',
        details: c.details || '',
        files: c.files || []
      });
      return '<div class="bento-card" role="button" tabindex="0" data-tone="' + escapeAttr(c.tone || '') + '" data-drawer="' + key +
        '" style="--span:' + span + '">' +
        (c.tag ? '<div class="bc-tag">' + escapeHtml(c.tag) + '</div>' : '') +
        (c.metric ? '<div class="bc-metric">' + escapeHtml(c.metric) + '</div>' : '') +
        '<div class="bc-title">' + escapeHtml(c.title || '') + '</div>' +
        (c.summary ? '<div class="bc-summary">' + escapeHtml(c.summary) + '</div>' : '') +
        '</div>';
    }).join('') + '</div>';
  }

  function renderSteps(pane, sec) {
    var steps = Array.isArray(sec.steps) ? sec.steps : [];
    if (!steps.length) return '';
    return '<div class="step-track">' + steps.map(function (s, i) {
      var status = s.status || 'pending';
      var key = registerDrawer(pane, {
        kicker: '步骤详情',
        title: s.title || ('第 ' + (i + 1) + ' 步'),
        tags: [status],
        summary: s.summary || '',
        details: s.details || '',
        files: s.files || []
      });
      return '<div class="step" role="button" tabindex="0" data-status="' + escapeAttr(status) + '" data-drawer="' + key + '">' +
        '<span class="dot"></span><span class="line"></span>' +
        '<div class="step-num">' + escapeHtml(s.step !== undefined ? s.step : String(i + 1)) + '</div>' +
        '<div class="step-title">' + escapeHtml(s.title || '') + '</div>' +
        (s.summary ? '<div class="step-summary">' + escapeHtml(s.summary) + '</div>' : '') +
        '</div>';
    }).join('') + '</div>';
  }

/* ==== VR_TABLE_UI_START ==== */
  function hideTableTip(card) {
    if (!card) return;
    card._tblTipTarget = null;
    var tip = $('.tbl-tip', card);
    if (tip) {
      tip.hidden = true;
      tip.removeAttribute('data-placement');
    }
  }

  function hidePaneTableTips(pane) {
    if (!pane || !pane.canvasRoot) return;
    $$('.tbl-card', pane.canvasRoot).forEach(hideTableTip);
  }

  function hideAllTableTips() {
    $$('.tbl-card').forEach(hideTableTip);
  }

  function tableRowKey(pane, row, columns) {
    var notes = [];
    columns.forEach(function (col) {
      var cell = TableCore.getCell(row, col.key);
      if (cell.note) notes.push((col.label || col.key) + '：' + cell.note);
    });
    var hasFiles = Array.isArray(row.files) && row.files.length > 0;
    if (!row.details && !row.summary && !hasFiles && !notes.length) return '';
    var details = row.details || '';
    if (notes.length) details = (details ? details + '\n\n' : '') + notes.map(function (line) {
      return '- ' + line;
    }).join('\n');
    var title = row.label || row.name || '';
    if (!title) {
      var first = TableCore.getCell(row, columns[0].key);
      title = first.text || row.id;
    }
    return registerDrawer(pane, {
      kicker: '表格行详情',
      title: title,
      tags: [row.is_baseline ? '基准' : '', row.emphasis ? '汇总' : ''].filter(Boolean),
      summary: row.summary || '',
      details: details,
      files: row.files || []
    });
  }

  function tableVisibleColumns(state) {
    return TableCore.selectVisibleColumns(
      state.columns,
      state.columnFilters,
      state.activeColumnFilters
    );
  }

  function tableHeadInnerHtml(state) {
    var columns = tableVisibleColumns(state);
    var html = '';
    var groups = TableCore.normalizeGroups(columns, state.groups);
    if (groups.length) {
      html += '<tr class="tbl-group-row"><th class="tbl-act-head"></th>';
      var cursor = 0;
      groups.forEach(function (group) {
        if (group.start > cursor) {
          html += '<th colspan="' + (group.start - cursor) + '"></th>';
        }
        html += '<th colspan="' + group.span + '" class="tbl-group-th">' + escapeHtml(group.label) + '</th>';
        cursor = group.start + group.span;
      });
      if (cursor < columns.length) {
        html += '<th colspan="' + (columns.length - cursor) + '"></th>';
      }
      html += '</tr>';
    }
    html += '<tr><th class="tbl-act-head" scope="col"></th>';
    columns.forEach(function (col) {
      var active = state.sortKey === col.key;
      var align = TableCore.alignOf(col, state.rows);
      html += '<th scope="col" data-tcol="' + escapeAttr(col.key) + '"' +
        (active ? ' class="sorted"' : '') + ' style="text-align:' + align + '">' +
        escapeHtml(col.label === undefined || col.label === null ? col.key : col.label) +
        (col.unit ? ' <span class="tbl-unit">(' + escapeHtml(col.unit) + ')</span>' : '') +
        '<span class="tbl-sort">' + (active ? (state.sortDir === 'asc' ? '↑' : '↓') : '') + '</span></th>';
    });
    html += '</tr>';
    return html;
  }

  function tableHeadHtml(state) {
    return '<thead>' + tableHeadInnerHtml(state) + '</thead>';
  }

  function tableCellHtml(state, row, col, baseRow) {
    var cell = TableCore.getCell(row, col.key);
    var decimals = state.decimals[col.key];
    var text = TableCore.cellExportText(cell, col, decimals);
    var classes = [];
    var rank = state.ranks[col.key];
    if (cell.num !== null && rank && rank.best !== null && Math.abs(cell.num - rank.best) < 1e-9) {
      classes.push('tbl-best');
    } else if (cell.num !== null && rank && rank.second !== null && Math.abs(cell.num - rank.second) < 1e-9) {
      classes.push('tbl-second');
    }
    if (cell.note) classes.push('tbl-cell-note');
    var inner = escapeHtml(text);
    if (classes.length || cell.note) {
      var attrs = ' class="' + classes.join(' ') + '"';
      if (cell.note) {
        var ariaLabel = text ? (text + '：' + cell.note) : cell.note;
        attrs += ' data-note="' + escapeAttr(cell.note) + '"' +
          ' tabindex="0" aria-label="' + escapeAttr(ariaLabel) + '"';
      }
      inner = '<span' + attrs + '>' + inner + '</span>';
    }
    if ((col.bar || cell.bar) && cell.num !== null) {
      var maxVal = TableCore.finite(cell.max) || TableCore.finite(col.max) || 100;
      var pct = Math.max(0, Math.min(100, (cell.num / (maxVal > 0 ? maxVal : 100)) * 100));
      inner += '<div class="tbl-meter"><i style="width:' + pct.toFixed(1) + '%"></i></div>';
      if (cell.sub) inner += '<div class="tbl-sub">' + escapeHtml(cell.sub) + '</div>';
    }
    if (state.showDelta && baseRow && row.id !== state.baselineId && cell.num !== null) {
      var baseCell = TableCore.getCell(baseRow, col.key);
      var delta = TableCore.computeDelta(cell.num, baseCell.num, col, decimals);
      if (delta) {
        inner += '<span class="tbl-delta" data-tone="' + delta.tone + '">&#916; ' + escapeHtml(delta.text) + '</span>';
      }
    }
    return '<td style="text-align:' + TableCore.alignOf(col, state.rows) + '">' + inner + '</td>';
  }

  function tableVisibleRows(state) {
    return TableCore.selectRows({
      rows: state.rows,
      columns: state.columns,
      activeFilters: state.activeFilters,
      query: state.query,
      sortKey: state.sortKey,
      sortDir: state.sortDir,
      baselineId: state.baselineId,
      pinBaseline: state.pinBaseline
    });
  }

  function tableFilterBarHtml(state) {
    if (!state.filters || !state.filters.length) return '';
    var meta = TableCore.countByFilter(state.rows, state.filters);
    var allActive = !state.activeFilters || !state.activeFilters.length;
    var excluded = TableCore.isBaselineExcluded(state.rows, state.baselineId, state.activeFilters);
    var html = '<div class="tbl-filter-bar" role="toolbar" aria-label="表格分类筛选">';
    if (state.columnFilters && state.columnFilters.length) {
      html += '<span class="tbl-filter-label">行组</span>';
    }
    (state.filterPresets || []).forEach(function (preset) {
      var pressed = TableCore.isPresetActive(state.activeFilters, preset.values);
      html += '<button type="button" class="tbl-pill tbl-preset-pill" data-tpreset="' +
        escapeAttr(preset.key) + '" aria-pressed="' + (pressed ? 'true' : 'false') + '">' +
        escapeHtml(preset.label) + '</button>';
    });
    html += '<button type="button" class="tbl-pill tbl-all-pill" data-tfilter-all="1" aria-pressed="' +
      (allActive ? 'true' : 'false') + '">全部 <span class="tbl-pill-count">' + meta.total + '</span></button>';
    html += '<span class="tbl-filter-sep" aria-hidden="true"></span>';
    state.filters.forEach(function (f) {
      var pressed = !allActive && state.activeFilters.indexOf(f.key) >= 0;
      var count = meta.counts[f.key] || 0;
      html += '<button type="button" class="tbl-pill" data-tfilter="' + escapeAttr(f.key) +
        '" aria-pressed="' + (pressed ? 'true' : 'false') + '">' + escapeHtml(f.label) +
        ' <span class="tbl-pill-count">' + count + '</span></button>';
    });
    html += '<button type="button" class="tbl-pill tbl-pin-base" data-tact="pin-base" aria-pressed="' +
      (state.pinBaseline ? 'true' : 'false') + '" title="保留参照基线以维持 Δ 对比"' +
      (excluded ? '' : ' hidden') + '>置顶参照基线</button>';
    html += '</div>';
    return html;
  }

  function tableColumnFilterBarHtml(state) {
    if (!state.columnFilters || !state.columnFilters.length) return '';
    var allActive = !state.activeColumnFilters || !state.activeColumnFilters.length;
    var totalCols = state.columnFilters.reduce(function (acc, g) { return acc + g.cols.length; }, 0);
    var html = '<div class="tbl-filter-bar tbl-col-filter-bar" role="toolbar" aria-label="表格列分组筛选">';
    html += '<span class="tbl-filter-label">列组</span>';
    (state.columnFilterPresets || []).forEach(function (preset) {
      var pressed = !allActive && TableCore.isPresetActive(state.activeColumnFilters, preset.values);
      html += '<button type="button" class="tbl-pill tbl-preset-pill" data-tcpreset="' +
        escapeAttr(preset.key) + '" aria-pressed="' + (pressed ? 'true' : 'false') + '">' +
        escapeHtml(preset.label) + '</button>';
    });
    html += '<button type="button" class="tbl-pill tbl-all-pill" data-tcfilter-all="1" aria-pressed="' +
      (allActive ? 'true' : 'false') + '">全部列 <span class="tbl-pill-count">' + totalCols + '</span></button>';
    html += '<span class="tbl-filter-sep" aria-hidden="true"></span>';
    state.columnFilters.forEach(function (g) {
      var pressed = !allActive && state.activeColumnFilters.indexOf(g.key) >= 0;
      html += '<button type="button" class="tbl-pill" data-tcfilter="' + escapeAttr(g.key) +
        '" aria-pressed="' + (pressed ? 'true' : 'false') + '">' + escapeHtml(g.label) +
        ' <span class="tbl-pill-count">' + g.cols.length + '</span></button>';
    });
    html += '</div>';
    return html;
  }

  function tableBodyHtml(state) {
    var visibleCols = tableVisibleColumns(state);
    var baseRow = null;
    if (state.baselineId) {
      for (var i = 0; i < state.rows.length; i++) {
        if (String(state.rows[i].id) === String(state.baselineId)) { baseRow = state.rows[i]; break; }
      }
    }
    var rows = tableVisibleRows(state);
    state.ranks = TableCore.rankColumns(visibleCols, rows);
    var html = '';
    rows.forEach(function (row, rowIdx) {
      var classes = [];
      if (String(row.id) === String(state.baselineId)) classes.push('is-base');
      if (row.emphasis) classes.push('emph');
      if (rowIdx > 0 && row.divider_before) classes.push('divider');
      var key = state.rowKeys[row.id] || '';
      html += '<tr' + (classes.length ? ' class="' + classes.join(' ') + '"' : '') +
        (key ? ' data-drawer="' + key + '"' : '') + '>';
      html += '<td class="tbl-act">';
      if (String(row.id) === String(state.baselineId)) {
        html += '<span class="tbl-base-tag">基准</span>';
      } else {
        html += '<button type="button" class="tbl-base-btn" data-base-row="' + escapeAttr(row.id) + '">设为基准</button>';
      }
      html += '</td>';
      visibleCols.forEach(function (col) { html += tableCellHtml(state, row, col, baseRow); });
      html += '</tr>';
    });
    if (!html) {
      html = '<tr><td class="tbl-empty" colspan="' + (visibleCols.length + 1) + '">没有匹配的行</td></tr>';
    }
    return html;
  }

  function tableExportText(state, kind) {
    var rows = tableVisibleRows(state);
    var visibleCols = tableVisibleColumns(state);
    if (kind === 'latex') {
      return TableCore.toLatex(visibleCols, rows, state.groups, { caption: state.caption });
    }
    if (kind === 'md') return TableCore.toMarkdown(visibleCols, rows, {});
    return TableCore.toCsv(visibleCols, rows);
  }

  function copyText(text) {
    return new Promise(function (resolve) {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        navigator.clipboard.writeText(text).then(function () { resolve(true); }, function () { resolve(false); });
      } else {
        resolve(false);
      }
    });
  }

  function showTableExport(card, state, kind) {
    state.exportKind = kind;
    var text = tableExportText(state, kind);
    var box = $('.tbl-export-box', card);
    var title = $('.tbl-export-title', card);
    if (title) {
      title.textContent = kind === 'latex' ? 'LaTeX · booktabs' : (kind === 'md' ? 'Markdown' : 'CSV');
    }
    var preview = $('.tbl-export-preview', card);
    if (preview) preview.textContent = text;
    if (box) box.hidden = false;
    copyText(text).then(function (ok) {
      toast(ok ? '已复制到剪贴板' : '剪贴板不可用，已显示导出内容');
    });
  }

  function renderTable(pane, sec) {
    var rawRows = Array.isArray(sec.rows) ? sec.rows : [];
    var columns = TableCore.inferColumns(sec.columns, rawRows);
    if (!columns.length || !rawRows.length) return '';
    var rows = TableCore.normalizeRows(rawRows);
    var baselineId = TableCore.resolveBaselineId(rows, sec.baseline_id);
    var filters = TableCore.normalizeFilters(sec.filters);
    var filterPresets = TableCore.normalizeFilterPresets(sec.filter_presets, filters);
    var activeFilters = filters.length ? TableCore.validateFilterKeys(sec.default_filters, filters) : [];
    var columnFilters = TableCore.normalizeColumnFilters(sec.column_filters, columns);
    var columnFilterPresets = TableCore.normalizeColumnFilterPresets(sec.column_filter_presets, columnFilters);
    var activeColumnFilters = columnFilters.length
      ? TableCore.validateColumnFilterKeys(sec.default_column_filters, columnFilters) : [];
    var id = 't' + (++pane.viewer.tableSeq);
    var state = {
      columns: columns, rows: rows, groups: Array.isArray(sec.groups) ? sec.groups : [],
      baselineId: baselineId,
      showDelta: sec.show_delta === undefined ? !!baselineId : !!sec.show_delta,
      searchable: sec.searchable === undefined ? rows.length >= 6 : !!sec.searchable,
      filters: filters,
      filterPresets: filterPresets,
      activeFilters: activeFilters,
      columnFilters: columnFilters,
      columnFilterPresets: columnFilterPresets,
      activeColumnFilters: activeColumnFilters,
      pinBaseline: true,
      query: '', sortKey: '', sortDir: 'desc', exportKind: '',
      caption: sec.caption || '', note: sec.note || '',
      rowKeys: {}, decimals: {}, ranks: {}
    };
    columns.forEach(function (col) {
      state.decimals[col.key] = TableCore.inferDecimals(col, rows.map(function (row) {
        return TableCore.getCell(row, col.key).num;
      }));
    });
    rows.forEach(function (row) {
      var key = tableRowKey(pane, row, columns);
      if (key) state.rowKeys[row.id] = key;
    });
    pane.viewer.tables[id] = state;
    var html = '<div class="tbl-card" data-tbl-id="' + id + '">' +
      '<div class="tbl-bar">' +
      (state.caption ? '<div class="tbl-caption">' + escapeHtml(state.caption) + '</div>' : '') +
      '<div class="tbl-tools">' +
      (state.searchable ? '<input type="search" class="tbl-search" placeholder="搜索行" aria-label="搜索表格">' : '') +
      '<button type="button" class="tbl-btn" data-tact="delta" aria-pressed="' + (state.showDelta ? 'true' : 'false') + '" title="与基准行对比">Δ 基准对比</button>' +
      '<button type="button" class="tbl-btn" data-tact="latex" title="复制 booktabs LaTeX">LaTeX</button>' +
      '<button type="button" class="tbl-btn" data-tact="md" title="复制 Markdown 表格">Markdown</button>' +
      '<button type="button" class="tbl-btn" data-tact="csv" title="复制 CSV">CSV</button>' +
      '</div></div>' +
      tableFilterBarHtml(state) +
      tableColumnFilterBarHtml(state) +
      '<div class="tbl-scroll"><table class="exp-tbl">' + tableHeadHtml(state) +
      '<tbody>' + tableBodyHtml(state) + '</tbody></table></div>' +
      (state.note ? '<div class="tbl-note">' + escapeHtml(state.note) + '</div>' : '') +
      '<div class="tbl-export-box" hidden><div class="tbl-export-head">' +
      '<span class="tbl-export-title">导出</span>' +
      '<button type="button" class="tbl-btn tbl-export-close">关闭</button></div>' +
      '<pre class="tbl-export-preview"></pre></div>' +
      '<div class="tbl-tip" role="tooltip" hidden></div>' +
      '</div>';
    return html;
  }

  function syncTableControls(card, state) {
    var search = $('.tbl-search', card);
    if (search && search.value !== state.query) search.value = state.query;
    $$('th[data-tcol]', card).forEach(function (th) {
      var active = th.getAttribute('data-tcol') === state.sortKey;
      th.classList.toggle('sorted', active);
      var mark = $('.tbl-sort', th);
      if (mark) mark.textContent = active ? (state.sortDir === 'asc' ? '↑' : '↓') : '';
    });
    var deltaBtn = $('[data-tact="delta"]', card);
    if (deltaBtn) deltaBtn.setAttribute('aria-pressed', state.showDelta ? 'true' : 'false');
    var allActive = !state.activeFilters || !state.activeFilters.length;
    var allBtn = $('[data-tfilter-all]', card);
    if (allBtn) allBtn.setAttribute('aria-pressed', allActive ? 'true' : 'false');
    $$('[data-tfilter]', card).forEach(function (btn) {
      var key = btn.getAttribute('data-tfilter');
      var pressed = !allActive && state.activeFilters.indexOf(key) >= 0;
      btn.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    });
    $$('[data-tpreset]', card).forEach(function (btn) {
      var key = btn.getAttribute('data-tpreset');
      var preset = null;
      for (var i = 0; i < (state.filterPresets || []).length; i++) {
        if (state.filterPresets[i].key === key) { preset = state.filterPresets[i]; break; }
      }
      var pressed = !!(preset && TableCore.isPresetActive(state.activeFilters, preset.values));
      btn.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    });
    var pinBtn = $('[data-tact="pin-base"]', card);
    if (pinBtn) {
      var excluded = TableCore.isBaselineExcluded(state.rows, state.baselineId, state.activeFilters);
      pinBtn.hidden = !excluded;
      pinBtn.setAttribute('aria-pressed', state.pinBaseline ? 'true' : 'false');
    }
    var colAllActive = !state.activeColumnFilters || !state.activeColumnFilters.length;
    var colAllBtn = $('[data-tcfilter-all]', card);
    if (colAllBtn) colAllBtn.setAttribute('aria-pressed', colAllActive ? 'true' : 'false');
    $$('[data-tcfilter]', card).forEach(function (btn) {
      var key = btn.getAttribute('data-tcfilter');
      var pressed = !colAllActive && state.activeColumnFilters.indexOf(key) >= 0;
      btn.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    });
    $$('[data-tcpreset]', card).forEach(function (btn) {
      var key = btn.getAttribute('data-tcpreset');
      var preset = null;
      for (var i = 0; i < (state.columnFilterPresets || []).length; i++) {
        if (state.columnFilterPresets[i].key === key) { preset = state.columnFilterPresets[i]; break; }
      }
      var pressed = !!(preset && !colAllActive && TableCore.isPresetActive(state.activeColumnFilters, preset.values));
      btn.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    });
  }

  function repaintTableCard(card, state) {
    hideTableTip(card);
    var thead = $('thead', card);
    if (thead) thead.innerHTML = tableHeadInnerHtml(state);
    var tbody = $('tbody', card);
    if (tbody) tbody.innerHTML = tableBodyHtml(state);
    syncTableControls(card, state);
    if (state.exportKind) {
      var box = $('.tbl-export-box', card);
      var preview = $('.tbl-export-preview', card);
      if (box && !box.hidden && preview) {
        preview.textContent = tableExportText(state, state.exportKind);
      }
    }
  }

  function bindTableTip(card) {
    var tip = $('.tbl-tip', card);
    if (!tip) return;
    function noteFrom(ev) {
      return ev.target && ev.target.closest ? ev.target.closest('.tbl-cell-note[data-note]') : null;
    }
    function showTip(target, ev) {
      var note = target ? (target.getAttribute('data-note') || '') : '';
      if (!note) { hideTableTip(card); return; }
      tip.textContent = note;
      tip.style.left = '0px';
      tip.style.top = '0px';
      tip.hidden = false;
      var anchorRect = target.getBoundingClientRect();
      var cardRect = card.getBoundingClientRect();
      var tipRect = tip.getBoundingClientRect();
      var tipW = tip.offsetWidth || tipRect.width || 240;
      var tipH = tip.offsetHeight || tipRect.height || 40;
      var pointer = (ev && typeof ev.clientX === 'number' && typeof ev.clientY === 'number')
        ? { x: ev.clientX, y: ev.clientY } : null;
      var pos = TableCore.computeTipPosition({
        anchor: anchorRect,
        pointer: pointer,
        tip: { width: tipW, height: tipH },
        viewport: { width: window.innerWidth || 1024, height: window.innerHeight || 768 },
        container: cardRect
      });
      tip.style.left = pos.left + 'px';
      tip.style.top = pos.top + 'px';
      tip.setAttribute('data-placement', pos.placement);
      card._tblTipTarget = target;
    }
    card.addEventListener('mouseover', function (ev) {
      var target = noteFrom(ev);
      if (!target || !card.contains(target)) { hideTableTip(card); return; }
      showTip(target, ev);
    });
    card.addEventListener('mousemove', function (ev) {
      var target = noteFrom(ev);
      if (!target || !card.contains(target)) {
        if (!tip.hidden) hideTableTip(card);
        return;
      }
      if (tip.hidden || card._tblTipTarget !== target) showTip(target, ev);
    });
    card.addEventListener('mouseout', function (ev) {
      var rel = ev.relatedTarget;
      var active = card._tblTipTarget;
      if (rel && active && (rel === active || (active.contains && active.contains(rel)))) return;
      var next = rel && rel.closest ? rel.closest('.tbl-cell-note[data-note]') : null;
      if (next && card.contains(next)) return;
      hideTableTip(card);
    });
    card.addEventListener('mouseleave', function () { hideTableTip(card); });
    card.addEventListener('focusin', function (ev) {
      var target = noteFrom(ev);
      if (!target || !card.contains(target)) {
        if (!tip.hidden) hideTableTip(card);
        return;
      }
      showTip(target, null);
    });
    card.addEventListener('focusout', function (ev) {
      var rel = ev.relatedTarget;
      var active = card._tblTipTarget;
      if (rel && active && (rel === active || (active.contains && active.contains(rel)))) return;
      hideTableTip(card);
    });
    var scrollBox = $('.tbl-scroll', card);
    if (scrollBox) {
      scrollBox.addEventListener('scroll', function () { hideTableTip(card); }, { passive: true });
    }
  }

  function bindTables(pane) {
    if (pane.canvasPane && !pane._tblTipScrollBound) {
      pane._tblTipScrollBound = true;
      pane.canvasPane.addEventListener('scroll', function () {
        hidePaneTableTips(pane);
      }, { passive: true });
    }
    $$('.tbl-card', pane.canvasRoot).forEach(function (card) {
      var id = card.getAttribute('data-tbl-id');
      var state = pane.viewer.tables[id];
      if (!state) return;
      bindTableTip(card);
      card.addEventListener('click', function (ev) {
        var th = ev.target && ev.target.closest ? ev.target.closest('th[data-tcol]') : null;
        if (!th || !card.contains(th)) return;
        var key = th.getAttribute('data-tcol');
        if (state.sortKey === key) {
          state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
        } else {
          state.sortKey = key;
          state.sortDir = 'desc';
        }
        repaintTableCard(card, state);
      });
      var search = $('.tbl-search', card);
      if (search) {
        search.addEventListener('input', function () {
          state.query = search.value;
          repaintTableCard(card, state);
        });
      }
      $$('[data-tfilter]', card).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var key = btn.getAttribute('data-tfilter') || '';
          if (!key) return;
          var next = (state.activeFilters || []).slice();
          var idx = next.indexOf(key);
          if (idx >= 0) next.splice(idx, 1);
          else next.push(key);
          state.activeFilters = TableCore.validateFilterKeys(next, state.filters);
          repaintTableCard(card, state);
        });
      });
      var allBtn = $('[data-tfilter-all]', card);
      if (allBtn) {
        allBtn.addEventListener('click', function () {
          state.activeFilters = [];
          repaintTableCard(card, state);
        });
      }
      $$('[data-tpreset]', card).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var key = btn.getAttribute('data-tpreset') || '';
          for (var i = 0; i < (state.filterPresets || []).length; i++) {
            if (state.filterPresets[i].key === key) {
              state.activeFilters = state.filterPresets[i].values.slice();
              repaintTableCard(card, state);
              return;
            }
          }
        });
      });
      $$('[data-tcfilter]', card).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var key = btn.getAttribute('data-tcfilter') || '';
          if (!key) return;
          var next = (state.activeColumnFilters || []).slice();
          var idx = next.indexOf(key);
          if (idx >= 0) next.splice(idx, 1);
          else next.push(key);
          state.activeColumnFilters = TableCore.validateColumnFilterKeys(next, state.columnFilters);
          repaintTableCard(card, state);
        });
      });
      var colAllBtn = $('[data-tcfilter-all]', card);
      if (colAllBtn) {
        colAllBtn.addEventListener('click', function () {
          state.activeColumnFilters = [];
          repaintTableCard(card, state);
        });
      }
      $$('[data-tcpreset]', card).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var key = btn.getAttribute('data-tcpreset') || '';
          for (var i = 0; i < (state.columnFilterPresets || []).length; i++) {
            if (state.columnFilterPresets[i].key === key) {
              state.activeColumnFilters = state.columnFilterPresets[i].values.slice();
              repaintTableCard(card, state);
              return;
            }
          }
        });
      });
      $$('[data-tact]', card).forEach(function (btn) {
        var act = btn.getAttribute('data-tact');
        if (act === 'delta') {
          btn.addEventListener('click', function () {
            state.showDelta = !state.showDelta;
            repaintTableCard(card, state);
          });
        } else if (act === 'pin-base') {
          btn.addEventListener('click', function () {
            state.pinBaseline = !state.pinBaseline;
            repaintTableCard(card, state);
          });
        } else if (act === 'latex' || act === 'md' || act === 'csv') {
          btn.addEventListener('click', function () { showTableExport(card, state, act); });
        }
      });
      var close = $('.tbl-export-close', card);
      if (close) {
        close.addEventListener('click', function () {
          state.exportKind = '';
          var box = $('.tbl-export-box', card);
          if (box) box.hidden = true;
        });
      }
      card.addEventListener('click', function (ev) {
        var target = ev.target && ev.target.closest ? ev.target.closest('.tbl-base-btn') : null;
        if (!target) return;
        ev.preventDefault();
        ev.stopPropagation();
        state.baselineId = target.getAttribute('data-base-row') || '';
        state.showDelta = !!state.baselineId;
        repaintTableCard(card, state);
      });
      syncTableControls(card, state);
    });
  }
/* ==== VR_TABLE_UI_END ==== */

  function chartDrawerKeys(pane, sec, kind, state) {
    if (kind === 'bar' || kind === 'line') {
      (Array.isArray(sec.series) ? sec.series : []).forEach(function (series, index) {
        if (!series) return;
        var key = series.name === undefined || series.name === null || String(series.name) === ''
          ? 'S' + (index + 1) : String(series.name);
        if (!series.details && !series.summary && !(Array.isArray(series.files) && series.files.length)) return;
        state.seriesKeys[index] = registerDrawer(pane, {
          kicker: kind === 'line' ? '折线系列' : '柱状系列',
          title: key,
          tags: [series.unit].filter(Boolean),
          summary: series.summary || '',
          details: series.details || '',
          files: series.files || []
        });
      });
      return;
    }
    if (kind === 'scatter') {
      (Array.isArray(sec.points) ? sec.points : []).forEach(function (point, index) {
        if (!point) return;
        if (!point.details && !point.summary && !(Array.isArray(point.files) && point.files.length)) return;
        state.pointKeys[index] = registerDrawer(pane, {
          kicker: '散点详情',
          title: point.label || ('点 ' + (index + 1)),
          tags: [point.group, point.highlight ? '重点' : ''].filter(Boolean),
          summary: point.summary || '',
          details: point.details || '',
          files: point.files || []
        });
      });
      return;
    }
    if (kind === 'heatmap') {
      if (Array.isArray(sec.cell_details)) {
        sec.cell_details.forEach(function (line, rowIdx) {
          if (!Array.isArray(line)) return;
          line.forEach(function (cell, colIdx) {
            if (!cell || typeof cell !== 'object') return;
            if (!cell.details && !cell.summary && !(Array.isArray(cell.files) && cell.files.length)) return;
            state.cellKeys[rowIdx + ':' + colIdx] = registerDrawer(pane, {
              kicker: '热力格详情',
              title: (cell.label || ((cell.row_label || rowIdx) + ' × ' + (cell.col_label || colIdx))),
              tags: cell.status ? [cell.status] : [],
              summary: cell.summary || '',
              details: cell.details || '',
              files: cell.files || []
            });
          });
        });
      }
      (Array.isArray(sec.cells) ? sec.cells : []).forEach(function (cell, index) {
        if (!cell) return;
        if (!cell.details && !cell.summary && !(Array.isArray(cell.files) && cell.files.length)) return;
        state.sparseKeys[index] = registerDrawer(pane, {
          kicker: '热力格详情',
          title: cell.label || ('格 ' + (index + 1)),
          tags: cell.status ? [cell.status] : [],
          summary: cell.summary || '',
          details: cell.details || '',
          files: cell.files || []
        });
      });
    }
  }

  function renderChart(pane, sec) {
    var id = 'c' + (++pane.viewer.chartSeq);
    var kind = ChartCore.chartKind(sec);
    if (['bar', 'line', 'scatter', 'heatmap'].indexOf(kind) < 0) kind = 'bar';
    var state = { sec: sec, kind: kind, hidden: {}, seriesKeys: {}, pointKeys: {}, cellKeys: {}, sparseKeys: {} };
    chartDrawerKeys(pane, sec, kind, state);
    pane.viewer.charts[id] = state;
    return '<div class="chart-card" data-chart-id="' + id + '" data-chart-kind="' + escapeAttr(kind) + '">' +
      '<div class="chart-stage"><div class="chart-svg-host"></div><div class="chart-tip" hidden></div></div>' +
      '<div class="chart-legend"></div>' +
      (sec.note ? '<div class="chart-note">' + escapeHtml(sec.note) + '</div>' : '') +
      '</div>';
  }

  function chartSpecFor(state) {
    var spec = {};
    Object.keys(state.sec).forEach(function (key) { spec[key] = state.sec[key]; });
    spec.chart_type = state.kind;
    spec.hiddenSeries = state.hidden;
    spec.title = state.sec.chart_title || '';
    return spec;
  }

  function chartGridHtml(layout) {
    var plot = layout.plot;
    var out = '';
    (layout.yAxis && layout.yAxis.ticks ? layout.yAxis.ticks : []).forEach(function (tick) {
      out += '<line class="chart-grid" x1="' + plot.x + '" y1="' + tick.y + '" x2="' +
        (plot.x + plot.w) + '" y2="' + tick.y + '"></line>';
      out += '<text class="chart-tick" x="' + (plot.x - 8) + '" y="' + (tick.y + 4) +
        '" text-anchor="end">' + escapeHtml(tick.label) + '</text>';
    });
    if (layout.yAxis && layout.yAxis.label) {
      var cx = Math.max(12, plot.x - 46);
      var cy = plot.y + plot.h / 2;
      out += '<text class="chart-axis-label" x="' + cx + '" y="' + cy +
        '" text-anchor="middle" transform="rotate(-90 ' + cx + ' ' + cy + ')">' +
        escapeHtml(layout.yAxis.label) + '</text>';
    }
    return out;
  }

  function chartRefHtml(layout) {
    var plot = layout.plot;
    return (layout.refLines || []).map(function (ref) {
      var out = '<line class="chart-ref" x1="' + plot.x + '" y1="' + ref.y + '" x2="' +
        (plot.x + plot.w) + '" y2="' + ref.y + '"></line>';
      if (ref.label) {
        out += '<text class="chart-ref-label" x="' + (plot.x + plot.w) + '" y="' + (ref.y - 5) +
          '" text-anchor="end">' + escapeHtml(ref.label) + '</text>';
      }
      return out;
    }).join('');
  }

  function chartXLabelsHtml(layout) {
    return (layout.xLabels || []).map(function (label) {
      return '<text class="chart-tick" x="' + label.x + '" y="' + label.y +
        '" text-anchor="' + (label.anchor || 'middle') + '">' + escapeHtml(label.text) + '</text>';
    }).join('');
  }

  function chartDrawerAttr(state, key) {
    return key ? ' data-drawer="' + key + '"' : '';
  }

  function chartSvgHtml(layout, state) {
    var plot = layout.plot;
    var out = '<svg class="chart-svg" viewBox="0 0 ' + layout.width + ' ' + layout.height +
      '" preserveAspectRatio="xMidYMid meet" role="img" aria-label="' +
      escapeAttr(layout.title || layout.kind) + '">';
    if (layout.title) {
      out += '<text class="chart-axis-label" x="' + plot.x + '" y="15">' + escapeHtml(layout.title) + '</text>';
    }
    if (layout.kind === 'heatmap') {
      layout.cells.forEach(function (cell) {
        var key = '';
        if (cell.sparseIndex !== null && cell.sparseIndex !== undefined) key = state.sparseKeys[cell.sparseIndex] || '';
        else key = state.cellKeys[cell.row + ':' + cell.col] || '';
        out += '<rect class="chart-cell" data-tone="' + escapeAttr(cell.tone) + '" x="' + cell.x +
          '" y="' + cell.y + '" width="' + cell.w + '" height="' + cell.h + '" rx="2" fill-opacity="' +
          cell.alpha + '" data-tip="' + escapeAttr(cell.tip) + '"' + chartDrawerAttr(state, key) + '></rect>';
        if (cell.text) {
          out += '<text class="chart-cell-text" x="' + (cell.x + cell.w / 2) + '" y="' +
            (cell.y + cell.h / 2 + 4) + '" text-anchor="middle">' + escapeHtml(cell.text) + '</text>';
        }
      });
      (layout.yLabels || []).forEach(function (label) {
        out += '<text class="chart-tick" x="' + label.x + '" y="' + label.y +
          '" text-anchor="' + (label.anchor || 'end') + '">' + escapeHtml(label.text) + '</text>';
      });
      out += chartXLabelsHtml(layout);
      out += '</svg>';
      return out;
    }
    out += chartGridHtml(layout);
    if (layout.kind === 'scatter') {
      (layout.xAxis && layout.xAxis.ticks ? layout.xAxis.ticks : []).forEach(function (tick) {
        out += '<line class="chart-grid" x1="' + tick.x + '" y1="' + plot.y + '" x2="' +
          tick.x + '" y2="' + (plot.y + plot.h) + '"></line>';
      });
      if (layout.xAxis && layout.xAxis.label) {
        out += '<text class="chart-axis-label" x="' + (plot.x + plot.w / 2) + '" y="' +
          (layout.height - 8) + '" text-anchor="middle">' + escapeHtml(layout.xAxis.label) + '</text>';
      }
    }
    out += chartRefHtml(layout);
    if (layout.kind === 'bar') {
      layout.bars.forEach(function (bar) {
        var key = state.seriesKeys[bar.seriesIndex] || '';
        out += '<rect class="chart-bar" x="' + bar.x + '" y="' + bar.y + '" width="' + bar.w +
          '" height="' + bar.h + '" rx="2" fill="' + escapeAttr(bar.color) + '" data-tip="' +
          escapeAttr(bar.tip) + '"' + chartDrawerAttr(state, key) + '></rect>';
      });
    } else if (layout.kind === 'line') {
      layout.lines.forEach(function (line) {
        if (!line.d) return;
        out += '<path class="chart-line' + (line.dashed ? ' dashed' : '') + '" stroke="' +
          escapeAttr(line.color) + '" d="' + line.d + '"></path>';
      });
      layout.points.forEach(function (point) {
        var key = state.seriesKeys[point.seriesIndex] || '';
        out += '<circle class="chart-point" cx="' + point.x + '" cy="' + point.y +
          '" r="3.2" fill="' + escapeAttr(point.color) + '" data-tip="' +
          escapeAttr(point.tip) + '"' + chartDrawerAttr(state, key) + '></circle>';
      });
    } else if (layout.kind === 'scatter') {
      if (layout.paretoPath) {
        out += '<path class="chart-pareto" d="' + layout.paretoPath + '"></path>';
      }
      layout.points.forEach(function (point) {
        var key = state.pointKeys[point.index] || '';
        out += '<circle class="chart-point" cx="' + point.x + '" cy="' + point.y + '" r="' +
          point.r + '" fill="' + escapeAttr(point.color) + '" fill-opacity="0.85" data-tip="' +
          escapeAttr(point.tip) + '"' + chartDrawerAttr(state, key) + '></circle>';
        if (point.label) {
          out += '<text class="chart-point-label" x="' + point.labelX + '" y="' + point.labelY +
            '" text-anchor="' + (point.labelAnchor || 'start') + '">' + escapeHtml(point.label) + '</text>';
        }
      });
    }
    out += chartXLabelsHtml(layout);
    out += '</svg>';
    return out;
  }

  function chartLegendHtml(layout, state) {
    if (layout.kind === 'heatmap') {
      var scale = layout.scale || {};
      return '<span class="chart-scale-label">' + escapeHtml(scale.mode || 'max_good') + ' · ' +
        escapeHtml(layout.scaleLabel || '') + '</span>';
    }
    return (layout.legend || []).map(function (item) {
      var key = item.key || item.name || '';
      var hidden = state.hidden[key] ? 'true' : 'false';
      return '<button type="button" class="chart-pill" data-series="' + escapeAttr(key) +
        '" data-hidden="' + hidden + '" aria-pressed="' + (hidden === 'true' ? 'false' : 'true') + '">' +
        '<i style="background:' + escapeAttr(item.color || 'var(--accent)') + '"></i>' +
        escapeHtml(item.name || key) + '</button>';
    }).join('');
  }

  function paintChart(pane, card) {
    var id = card.getAttribute('data-chart-id');
    var state = pane.viewer.charts[id];
    if (!state) return;
    var layout = ChartCore.layoutChart(chartSpecFor(state));
    var host = $('.chart-svg-host', card);
    if (host) host.innerHTML = chartSvgHtml(layout, state);
    var legend = $('.chart-legend', card);
    if (legend) {
      legend.innerHTML = chartLegendHtml(layout, state);
      if (layout.kind !== 'heatmap') {
        $$('.chart-pill', legend).forEach(function (pill) {
          pill.addEventListener('click', function () {
            var key = pill.getAttribute('data-series');
            if (!key) return;
            if (state.hidden[key]) delete state.hidden[key];
            else state.hidden[key] = true;
            paintChart(pane, card);
          });
        });
      }
    }
  }

  function bindCharts(pane) {
    $$('.chart-card', pane.canvasRoot).forEach(function (card) {
      paintChart(pane, card);
      var stage = $('.chart-stage', card);
      var tip = $('.chart-tip', card);
      if (!stage || !tip) return;
      stage.addEventListener('mousemove', function (ev) {
        var target = ev.target && ev.target.closest ? ev.target.closest('[data-tip]') : null;
        if (!target) { tip.hidden = true; return; }
        tip.textContent = target.getAttribute('data-tip') || '';
        tip.hidden = false;
        var box = stage.getBoundingClientRect();
        var x = ev.clientX - box.left;
        var y = ev.clientY - box.top;
        tip.style.left = Math.round(Math.max(6, Math.min(box.width - 160, x + 14))) + 'px';
        tip.style.top = Math.round(Math.max(6, y - 34)) + 'px';
      });
      stage.addEventListener('mouseleave', function () { tip.hidden = true; });
    });
  }

  function renderExplorer(pane, sec) {
    var tabs = Array.isArray(sec.tabs) ? sec.tabs : (Array.isArray(sec.items) ? sec.items : []);
    if (!tabs.length) return '';
    var expIdx = ++pane.viewer.explorerSeq;
    var activeIdx = 0;
    if (Number.isInteger(sec.default_tab) && sec.default_tab >= 0 && sec.default_tab < tabs.length) {
      activeIdx = sec.default_tab;
    } else if (typeof sec.default_tab === 'string') {
      for (var di = 0; di < tabs.length; di++) {
        if (tabs[di] && String(tabs[di].id || '') === sec.default_tab) { activeIdx = di; break; }
      }
    }
    var keyCounts = Object.create(null);
    var tabKeys = tabs.map(function (t, i) {
      t = t || {};
      var kind = (t.id != null && String(t.id) !== '') ? 'id' : 'lbl';
      var raw = kind === 'id' ? String(t.id) : String(t.label || t.title || i);
      var bucket = JSON.stringify([kind, raw]);
      var seen = keyCounts[bucket] || 0;
      keyCounts[bucket] = seen + 1;
      return JSON.stringify([kind, raw, seen]);
    });
    var expSig = String(sec.title || '') + '::' + tabKeys.join('|');
    var subHtml = sec.subtitle ? '<div class="exp-sub">' + escapeHtml(sec.subtitle) + '</div>' : '';
    var tabBtns = tabs.map(function (t, i) {
      t = t || {};
      var selected = i === activeIdx;
      var tKey = tabKeys[i];
      var stepText = t.step ? '<span class="exp-tab-step">' + escapeHtml(String(t.step)) + '</span>' : '';
      var lblText = escapeHtml(t.label || t.title || ('Tab ' + (i + 1)));
      var badgeText = t.badge ? '<span class="exp-tab-badge">' + escapeHtml(String(t.badge)) + '</span>' : '';
      return '<button type="button" class="exp-tab" role="tab" data-exp-tab="' + i + '" data-exp-key="' + escapeAttr(tKey) + '"' +
        ' id="exp-' + pane.name + '-' + expIdx + '-t' + i + '"' +
        ' aria-selected="' + (selected ? 'true' : 'false') + '"' +
        ' aria-controls="exp-' + pane.name + '-' + expIdx + '-p' + i + '"' +
        ' tabindex="' + (selected ? '0' : '-1') + '">' +
        stepText + '<span>' + lblText + '</span>' + badgeText + '</button>';
    }).join('');
    var panels = tabs.map(function (t, i) {
      t = t || {};
      var selected = i === activeIdx;
      var codeText = typeof t.code === 'string' ? t.code
        : (typeof t.formula === 'string' ? t.formula
          : (typeof t.snippet === 'string' ? t.snippet : ''));
      var hasCode = !!codeText.trim();
      var tabVisSpec = null;
      if (t.visual && typeof t.visual === 'object') {
        tabVisSpec = Object.assign({}, t.visual);
      } else if (typeof t.visual === 'string' && t.visual.trim()) {
        tabVisSpec = { html: t.visual };
      } else if ((typeof t.html === 'string' && t.html.trim()) || (typeof t.svg === 'string' && t.svg.trim())) {
        tabVisSpec = {
          html: t.html, svg: t.svg, css: t.css, caption: t.visual_caption || '',
          interactive: t.interactive, height: t.height, bleed: t.bleed, drawers: t.drawers
        };
      }
      var visHtml = tabVisSpec ? renderVisual(pane, tabVisSpec, (sec.title || '探索器') + (t.step ? ' · ' + t.step : '')) : '';
      var hasVis = !!visHtml;
      var points = Array.isArray(t.points) ? t.points : (Array.isArray(t.bullets) ? t.bullets : []);
      var metrics = Array.isArray(t.metrics) ? t.metrics : [];
      var hasDrawer = !!(t.details || (Array.isArray(t.files) && t.files.length));
      var dKey = hasDrawer ? registerDrawer(pane, {
        kicker: (sec.title || '探索器') + (t.step ? ' · ' + t.step : ''),
        title: t.title || t.label || '',
        tags: [t.badge].filter(Boolean),
        summary: t.summary || '',
        details: t.details || '',
        files: t.files || []
      }) : '';
      var pointsHtml = points.length
        ? '<ul class="exp-points">' + points.map(function (pt) {
          return '<li>' + escapeHtml(String(pt || '')) + '</li>';
        }).join('') + '</ul>'
        : '';
      var metricsHtml = metrics.length
        ? '<div class="exp-metrics">' + metrics.map(function (m) {
          m = m || {};
          return '<div class="exp-metric" data-status="' + escapeAttr(m.status || '') + '">' +
            '<span class="exp-metric-val">' + escapeHtml(m.value != null ? String(m.value) : '') + '</span>' +
            '<span class="exp-metric-lbl">' + escapeHtml(m.label || '') + '</span>' +
          '</div>';
        }).join('') + '</div>'
        : '';
      var footHtml = dKey
        ? '<div class="exp-foot"><button type="button" class="ghost-btn" data-drawer="' + dKey + '">查看完整详情 →</button></div>'
        : '';
      var codeHtml = hasCode
        ? '<div class="exp-code-card">' +
            '<div class="exp-code-bar">' +
              '<span>' + escapeHtml(t.code_label || t.lang || '公式 / 伪代码') + '</span>' +
              '<button type="button" class="exp-copy-btn">复制</button>' +
            '</div>' +
            '<pre class="exp-code-pre"><code>' + escapeHtml(codeText) + '</code></pre>' +
          '</div>'
        : '';
      var hasRight = hasCode || hasVis;
      var rightColHtml = hasCode ? codeHtml : (hasVis ? '<div class="exp-visual">' + visHtml + '</div>' : '');
      var bottomVisHtml = (hasCode && hasVis) ? '<div class="exp-visual-full">' + visHtml + '</div>' : '';
      return '<div class="exp-panel" role="tabpanel" tabindex="0" data-exp-panel="' + i + '"' +
        ' data-layout="' + (hasRight ? 'split' : 'single') + '"' +
        ' id="exp-' + pane.name + '-' + expIdx + '-p' + i + '"' +
        ' aria-labelledby="exp-' + pane.name + '-' + expIdx + '-t' + i + '"' +
        (selected ? '' : ' hidden') + '>' +
          '<div class="exp-main">' +
            (t.title ? '<h3 class="exp-title">' + escapeHtml(t.title) + '</h3>' : '') +
            (t.summary ? '<p class="exp-summary">' + escapeHtml(t.summary) + '</p>' : '') +
            pointsHtml + metricsHtml + footHtml +
          '</div>' +
          rightColHtml +
          bottomVisHtml +
        '</div>';
    }).join('');
    return '<div class="exp-box" data-explorer-id="' + expIdx + '" data-exp-sig="' + escapeAttr(expSig) + '">' +
      '<div class="exp-head">' + subHtml + '<div class="exp-tabs" role="tablist">' + tabBtns + '</div></div>' +
      panels +
    '</div>';
  }

  function activateExplorerTab(box, idx, moveFocus) {
    var tabs = $$('.exp-tab', box);
    var panels = $$('.exp-panel', box);
    if (idx < 0 || idx >= tabs.length) return;
    tabs.forEach(function (btn, i) {
      var on = i === idx;
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
      btn.tabIndex = on ? 0 : -1;
      if (on && moveFocus) btn.focus();
    });
    panels.forEach(function (panel, i) {
      panel.hidden = i !== idx;
      if (i === idx) {
        $$('.vis-iframe', panel).forEach(function (frame) {
          if (frame && frame.contentWindow) {
            try { frame.contentWindow.postMessage({ type: 'vr-measure' }, '*'); } catch (err) { /* ignore */ }
          }
        });
      }
    });
  }

  function bindExplorers(pane) {
    $$('.exp-box', pane.canvasRoot).forEach(function (box) {
      var tablist = $('.exp-tabs', box);
      if (!tablist) return;
      var tabs = $$('.exp-tab', tablist);
      tablist.addEventListener('click', function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest('.exp-tab') : null;
        if (!btn) return;
        var idx = Number(btn.dataset.expTab);
        if (Number.isInteger(idx)) activateExplorerTab(box, idx, false);
      });
      tablist.addEventListener('keydown', function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest('.exp-tab') : null;
        if (!btn) return;
        var cur = Number(btn.dataset.expTab);
        if (!Number.isInteger(cur)) return;
        if (ev.key === 'ArrowRight') { ev.preventDefault(); activateExplorerTab(box, (cur + 1) % tabs.length, true); }
        else if (ev.key === 'ArrowLeft') { ev.preventDefault(); activateExplorerTab(box, (cur - 1 + tabs.length) % tabs.length, true); }
        else if (ev.key === 'Home') { ev.preventDefault(); activateExplorerTab(box, 0, true); }
        else if (ev.key === 'End') { ev.preventDefault(); activateExplorerTab(box, tabs.length - 1, true); }
      });
      $$('.exp-copy-btn', box).forEach(function (copyBtn) {
        copyBtn.addEventListener('click', function (ev) {
          ev.stopPropagation();
          var card = copyBtn.closest('.exp-code-card');
          var pre = card ? $('.exp-code-pre', card) : null;
          var txt = pre ? pre.textContent : '';
          if (!txt) return;
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(txt).then(function () {
              copyBtn.textContent = '已复制';
              setTimeout(function () { copyBtn.textContent = '复制'; }, 1400);
            }).catch(function () { toast('复制失败，请手动选中复制'); });
          } else {
            toast('当前浏览器不支持剪贴板 API');
          }
        });
      });
    });
  }

  function parseFiniteNum(v) {
    if (v === null || v === undefined || typeof v === 'boolean') return null;
    if (typeof v === 'string' && v.trim() === '') return null;
    var n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function renderBars(pane, sec) {
    var items = Array.isArray(sec.items) ? sec.items : (Array.isArray(sec.bars) ? sec.bars : []);
    if (!items.length) return '';
    var unit = typeof sec.unit === 'string' ? sec.unit : '';
    var baseline = parseFiniteNum(sec.baseline);
    var parsedVals = items.map(function (it) { return parseFiniteNum(it && it.value); });
    var minVal = 0;
    var maxVal = 0;
    parsedVals.forEach(function (v) {
      if (v === null) return;
      if (v < minVal) minVal = v;
      if (v > maxVal) maxVal = v;
    });
    if (baseline !== null) {
      if (baseline < minVal) minVal = baseline;
      if (baseline > maxVal) maxVal = baseline;
    }
    var explicitMax = parseFiniteNum(sec.max);
    var explicitMin = parseFiniteNum(sec.min);
    if (explicitMin !== null) minVal = Math.min(minVal, explicitMin);
    if (explicitMax !== null && explicitMax > minVal) {
      maxVal = Math.max(maxVal, explicitMax);
    } else if (minVal >= 0) {
      if (unit === '%' && maxVal > 0 && maxVal <= 100) maxVal = 100;
      else if (maxVal > 0 && Number.isFinite(maxVal * 1.08)) maxVal = maxVal * 1.08;
      else if (!(maxVal > 0)) maxVal = 100;
    } else {
      if (maxVal > 0 && Number.isFinite(maxVal * 1.08)) maxVal = maxVal * 1.08;
      if (Number.isFinite(minVal * 1.08)) minVal = minVal * 1.08;
    }
    var normScale = Math.max(Math.abs(minVal), Math.abs(maxVal));
    if (!(normScale > 0) || !Number.isFinite(normScale)) { minVal = 0; maxVal = 100; normScale = 100; }
    var sMin = minVal / normScale;
    var sMax = maxVal / normScale;
    var sRange = sMax - sMin;
    if (!(sRange > 0) || !Number.isFinite(sRange)) { sMin = 0; sMax = 1; sRange = 1; normScale = 100; }
    function toPct(val) {
      var p = (((val / normScale) - sMin) / sRange) * 100;
      return Number.isFinite(p) ? Math.max(0, Math.min(100, p)) : 0;
    }
    var hasNegative = sMin < 0;
    var zeroPct = toPct(0);
    var basePct = (baseline !== null && baseline >= minVal && baseline <= maxVal) ? toPct(baseline) : null;
    var baseText = sec.baseline_label || (baseline !== null ? ('基准 ' + baseline + unit) : '');
    var metaHtml = (sec.caption || sec.baseline_label)
      ? '<div class="bars-meta">' +
          '<span>' + escapeHtml(sec.caption || '') + '</span>' +
          (sec.baseline_label ? '<span>基准线：' + escapeHtml(sec.baseline_label) + '</span>' : '') +
        '</div>'
      : '';
    var srBaseHtml = (basePct !== null && !sec.baseline_label)
      ? '<span class="sr-only">基准线：' + escapeHtml(baseText) + '</span>'
      : '';
    var hasDelta = items.some(function (it) { return it && it.delta != null && it.delta !== ''; });
    var rowsHtml = items.map(function (it, idx) {
      it = it || {};
      var num = parsedVals[idx];
      var fillLeft = 0;
      var fillWidth = 0;
      if (num !== null) {
        var valPct = toPct(num);
        if (hasNegative) {
          fillLeft = Math.min(zeroPct, valPct);
          fillWidth = Math.abs(valPct - zeroPct);
        } else {
          fillLeft = 0;
          fillWidth = valPct;
        }
      }
      var display = it.display != null && it.display !== ''
        ? String(it.display)
        : (num !== null ? (String(num) + unit) : '—');
      var deltaStr = it.delta != null && it.delta !== '' ? String(it.delta) : '';
      var deltaSign = deltaStr.charAt(0) === '+' ? 'pos' : (deltaStr.charAt(0) === '-' ? 'neg' : '');
      var hasDrawer = !!(it.details || (Array.isArray(it.files) && it.files.length));
      var dKey = hasDrawer ? registerDrawer(pane, {
        kicker: sec.title || '指标对比',
        title: it.label || '',
        tags: [display, deltaStr].filter(Boolean),
        summary: it.note || '',
        details: it.details || '',
        files: it.files || []
      }) : '';
      var deltaHtml = hasDelta
        ? (deltaStr
          ? '<span class="bars-delta" data-sign="' + deltaSign + '">' + escapeHtml(deltaStr) + '</span>'
          : '<span class="bars-delta-empty" aria-hidden="true"></span>')
        : '';
      return '<div class="bars-row" data-tone="' + escapeAttr(it.tone || '') + '"' +
        (dKey ? ' role="button" tabindex="0" data-drawer="' + dKey + '"' : '') + '>' +
        '<div class="bars-lbl-wrap">' +
          '<span class="bars-lbl" title="' + escapeAttr(it.label || '') + '">' + escapeHtml(it.label || '') + '</span>' +
          (it.note ? '<span class="bars-note">' + escapeHtml(it.note) + '</span>' : '') +
        '</div>' +
        '<div class="bars-track" aria-label="' + escapeAttr((it.label || '') + ' ' + display + (basePct !== null ? '，' + baseText : '')) + '">' +
          (hasNegative ? '<div class="bars-zero-axis" style="left:' + zeroPct.toFixed(1) + '%"></div>' : '') +
          '<div class="bars-fill" style="left:' + fillLeft.toFixed(1) + '%;width:' + fillWidth.toFixed(1) + '%"></div>' +
          (basePct !== null ? '<div class="bars-baseline" style="left:' + basePct.toFixed(1) + '%" title="' + escapeAttr(baseText) + '"></div>' : '') +
        '</div>' +
        '<div class="bars-val-wrap">' +
          '<span class="bars-val">' + escapeHtml(display) + '</span>' +
          deltaHtml +
        '</div>' +
      '</div>';
    }).join('');
    return '<div class="bars-card">' + metaHtml + srBaseHtml + '<div class="bars-list" data-has-delta="' + (hasDelta ? 'true' : 'false') + '">' + rowsHtml + '</div></div>';
  }

  function bindCanvasToc(pane) {
    var toc = $('.canvas-toc', pane.canvasRoot);
    if (!toc) return;
    var pills = $$('.canvas-toc-pill', toc);
    toc.addEventListener('click', function (ev) {
      var pill = ev.target && ev.target.closest ? ev.target.closest('.canvas-toc-pill') : null;
      if (!pill) return;
      var targetId = pill.dataset.target;
      var secEl = targetId ? document.getElementById(targetId) : null;
      if (secEl) {
        secEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
        var heading = $('.cv-sec-title', secEl) || secEl;
        if (heading && typeof heading.focus === 'function') {
          try { heading.focus({ preventScroll: true }); } catch (err) { heading.focus(); }
        }
      }
      pills.forEach(function (p) { p.classList.toggle('active', p === pill); });
    });
  }

  /* ---------- Visual 混合画布区块（Shadow DOM 默认 / interactive 沙箱 iframe） ---------- */

  var visualIframeRegistry = Object.create(null);
  var visualTokenSeq = 0;

  function makeVisualToken() {
    visualTokenSeq += 1;
    var rnd = Math.random().toString(36).slice(2, 10);
    return 'vrvis-' + visualTokenSeq + '-' + rnd;
  }

  function clearPaneVisualTokens(pane) {
    if (!pane || !pane.viewer || !Array.isArray(pane.viewer.visualTokens)) return;
    pane.viewer.visualTokens.forEach(function (tok) { delete visualIframeRegistry[tok]; });
    pane.viewer.visualTokens = [];
  }

  function buildVisualIframeSrcdoc(spec, pt, token) {
    var mode = app.theme === 'dark' ? 'dark' : 'light';
    var safeAcc = (pt && pt.accent) || (mode === 'dark' ? '#2dd4bf' : '#0f766e');
    var safeSoft = (pt && pt.soft) || (mode === 'dark' ? 'rgba(45,212,191,.14)' : 'rgba(15,118,110,.10)');
    var safeFg = (pt && pt.fg) || (mode === 'dark' ? '#0d1117' : '#ffffff');
    var bodyContent = (spec.html || '') + (spec.svg ? ('\n' + spec.svg) : '');
    var authorCss = typeof spec.css === 'string' ? spec.css.replace(/<\/style/gi, '<\\/style') : '';
    var bridgeJs =
      '(function(){' +
      'var d=document.documentElement;var TOK=' + JSON.stringify(token) + ';var lastTrigger=null;' +
      'd.dataset.theme=' + JSON.stringify(mode) + ';' +
      'd.style.setProperty("--accent",' + JSON.stringify(safeAcc) + ');' +
      'd.style.setProperty("--accent-soft",' + JSON.stringify(safeSoft) + ');' +
      'd.style.setProperty("--accent-fg",' + JSON.stringify(safeFg) + ');' +
      'function measure(){' +
      '  var wrap=document.getElementById("vr-vis-wrap");' +
      '  var rect=wrap&&wrap.getBoundingClientRect?wrap.getBoundingClientRect():null;' +
      '  var h=rect?Math.ceil(rect.height):(document.body?document.body.offsetHeight:0);' +
      '  var hidden=rect&&rect.width===0&&h===0&&(!document.documentElement||!document.documentElement.clientWidth);' +
      '  if(!hidden&&h>=0&&window.parent&&window.parent!==window){window.parent.postMessage({type:"vr-visual-resize",token:TOK,height:h},"*");}' +
      '}' +
      'window.addEventListener("message",function(e){' +
      '  if(window.parent===window||!e||e.source!==window.parent)return;' +
      '  var m=e.data;if(!m)return;' +
      '  if(m.type==="vr-theme"){' +
      '    if(m.theme==="dark"||m.theme==="light")d.dataset.theme=m.theme;' +
      '    if(typeof m.accent==="string"&&/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(m.accent))d.style.setProperty("--accent",m.accent);' +
      '    if(typeof m.accentSoft==="string"&&/^rgba\\([0-9.,\\s]+\\)$/.test(m.accentSoft))d.style.setProperty("--accent-soft",m.accentSoft);' +
      '    if(typeof m.accentFg==="string"&&/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(m.accentFg))d.style.setProperty("--accent-fg",m.accentFg);' +
      '  }else if(m.type==="vr-measure"){measure();}' +
      '  else if(m.type==="vr-restore-focus"){' +
      '    var target=(lastTrigger&&lastTrigger.isConnected)?lastTrigger:null;' +
      '    if(!target&&typeof m.key==="string"&&m.key){' +
      '      var all=document.querySelectorAll("[data-vr-drawer],[data-drawer]");' +
      '      for(var i=0;i<all.length;i++){if((all[i].getAttribute("data-vr-drawer")||all[i].getAttribute("data-drawer"))===m.key){target=all[i];break;}}' +
      '    }' +
      '    if(target&&typeof target.focus==="function"){try{target.focus({preventScroll:true});}catch(err){target.focus();}}' +
      '  }' +
      '});' +
      'function triggerDrawer(el){' +
      '  if(!el)return;lastTrigger=el;var key=el.getAttribute("data-vr-drawer")||el.getAttribute("data-drawer");' +
      '  if(key&&window.parent&&window.parent!==window){window.parent.postMessage({type:"vr-visual-drawer",token:TOK,key:key},"*");}' +
      '}' +
      'document.addEventListener("click",function(ev){' +
      '  var el=ev.target&&ev.target.closest?ev.target.closest("[data-vr-drawer],[data-drawer]"):null;if(el)triggerDrawer(el);' +
      '});' +
      'document.addEventListener("keydown",function(ev){' +
      '  if(ev.key!=="Enter"&&ev.key!==" ")return;' +
      '  var el=ev.target&&ev.target.closest?ev.target.closest("[data-vr-drawer],[data-drawer]"):null;' +
      '  if(el){ev.preventDefault();triggerDrawer(el);}' +
      '});' +
      'if(window.parent&&window.parent!==window){window.parent.postMessage({type:"vr-visual-ready",token:TOK},"*");}' +
      'window.addEventListener("load",function(){' +
      '  document.querySelectorAll("[data-vr-drawer],[data-drawer]").forEach(function(el){' +
      '    if(!/^(BUTTON|A|INPUT|SELECT|TEXTAREA)$/.test(el.tagName)){if(!el.hasAttribute("tabindex"))el.setAttribute("tabindex","0");if(!el.hasAttribute("role"))el.setAttribute("role","button");}' +
      '  });' +
      '  measure();' +
      '  var wrap=document.getElementById("vr-vis-wrap");' +
      '  if(typeof ResizeObserver!=="undefined"&&wrap){new ResizeObserver(measure).observe(wrap);}' +
      '});' +
      '})();';
    return '<!DOCTYPE html><html lang="zh-CN" data-theme="' + mode + '"><head><meta charset="utf-8">' +
      '<style id="vr-design-tokens">' +
      '*{box-sizing:border-box;}' +
      ':root{color-scheme:light;--bg:#ffffff;--bg-soft:#f6f8fa;--bg-elev:#ffffff;--fg:#1f2328;--fg-muted:#6b7280;--border:#eaeef2;--border-strong:#d8dee4;--accent:' + safeAcc + ';--accent-soft:' + safeSoft + ';--accent-fg:' + safeFg + ';--code-bg:#f6f8fa;--ok:#16a34a;--warn:#d97706;--err:#dc2626;--info:#0284c7;--vc-0:#0f766e;--vc-1:#0284c7;--vc-2:#16a34a;--vc-3:#d97706;--vc-4:#7e22ce;--vc-5:#dc2626;--radius:12px;--radius-lg:16px;--shadow:0 4px 14px rgba(15,23,42,.10);}' +
      'html[data-theme="dark"]{color-scheme:dark;--bg:#0d1117;--bg-soft:#161b22;--bg-elev:#161b22;--fg:#e6edf3;--fg-muted:#8b949e;--border:#21262d;--border-strong:#30363d;--code-bg:#161b22;--ok:#3fb950;--warn:#d29922;--err:#f85149;--info:#38bdf8;--vc-0:#2dd4bf;--vc-1:#38bdf8;--vc-2:#3fb950;--vc-3:#d29922;--vc-4:#c084fc;--vc-5:#f85149;--shadow:0 4px 14px rgba(0,0,0,.45);}' +
      'html,body{margin:0;padding:0;background:transparent;color:var(--fg);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif;font-size:14px;line-height:1.55;-webkit-font-smoothing:antialiased;}' +
      '#vr-vis-wrap{display:flow-root;}' +
      'svg{max-width:100%;height:auto;display:block;}' +
      '[data-vr-drawer],[data-drawer]{cursor:pointer;}' +
      '[data-vr-drawer]:focus-visible,[data-drawer]:focus-visible{outline:2px solid var(--accent);outline-offset:2px;}' +
      '</style>' +
      (authorCss ? ('<style>' + authorCss + '</style>') : '') +
      '<scr' + 'ipt>' + bridgeJs.replace(/<\/script/gi, '<\\/script') + '</scr' + 'ipt>' +
      '</head><body><div id="vr-vis-wrap">' + bodyContent + '</div></body></html>';
  }

  function makeVisualKey(pane, sec, kickerFallback, rawHtml, rawSvg) {
    if (!pane.viewer.visualKeyCounts) pane.viewer.visualKeyCounts = Object.create(null);
    var base;
    if (sec && typeof sec.id === 'string' && sec.id.trim()) {
      base = 'id:' + sec.id.trim();
    } else {
      var drawerSig = '';
      if (sec && sec.drawers && typeof sec.drawers === 'object' && !Array.isArray(sec.drawers)) {
        drawerSig = Object.keys(sec.drawers).sort().map(function (k) {
          var d = sec.drawers[k];
          if (!d || typeof d !== 'object') return k;
          return JSON.stringify([
            k,
            d.kicker || '',
            d.title || '',
            d.summary || '',
            d.details || '',
            Array.isArray(d.tags) ? d.tags : [],
            Array.isArray(d.files) ? d.files : []
          ]);
        }).join('|');
      }
      var raw = [
        (sec && sec.title) || kickerFallback || '',
        (sec && sec.caption) || '',
        typeof (sec && sec.css) === 'string' ? sec.css : '',
        (sec && sec.details) || '',
        JSON.stringify(Array.isArray(sec && sec.tags) ? sec.tags : []),
        JSON.stringify(Array.isArray(sec && sec.files) ? sec.files : []),
        (sec && sec.interactive === true) ? '1' : '0',
        (sec && sec.bleed) ? '1' : '0',
        rawHtml || '',
        rawSvg || '',
        drawerSig
      ].join('\u001f');
      var h1 = 2166136261;
      var h2 = 2166136261;
      for (var i = 0; i < raw.length; i++) {
        var c = raw.charCodeAt(i);
        h1 = Math.imul(h1 ^ c, 16777619) >>> 0;
        h2 = Math.imul(h2 ^ (c + i), 2246822519) >>> 0;
      }
      base = 'sig:' + h1.toString(16) + ':' + h2.toString(16) + ':' + raw.length;
    }
    var idx = pane.viewer.visualKeyCounts[base] || 0;
    pane.viewer.visualKeyCounts[base] = idx + 1;
    return encodeURIComponent(base) + '#' + idx;
  }

  function renderVisual(pane, sec, kickerFallback) {
    if (!sec || typeof sec !== 'object') return '';
    var rawHtml = typeof sec.html === 'string' ? sec.html : '';
    var rawSvg = typeof sec.svg === 'string' ? sec.svg : '';
    if (!rawHtml.trim() && !rawSvg.trim()) return '';
    if (!pane.viewer.visuals) pane.viewer.visuals = Object.create(null);
    if (!pane.viewer.visualSeq) pane.viewer.visualSeq = 0;
    var visId = 'v' + (++pane.viewer.visualSeq);
    var visKey = makeVisualKey(pane, sec, kickerFallback, rawHtml, rawSvg);
    var drawerMap = Object.create(null);
    if (sec.drawers && typeof sec.drawers === 'object' && !Array.isArray(sec.drawers)) {
      Object.keys(sec.drawers).forEach(function (k) {
        var item = sec.drawers[k];
        if (!item || typeof item !== 'object') return;
        drawerMap[k] = {
          kicker: item.kicker || sec.title || kickerFallback || '可视化详情',
          title: item.title || k,
          tags: Array.isArray(item.tags) ? item.tags : [],
          summary: item.summary || '',
          details: item.details || '',
          files: Array.isArray(item.files) ? item.files : []
        };
      });
    }
    var isInteractive = sec.interactive === true;
    var heightNum = parseFiniteNum(sec.height);
    var initHeight = heightNum !== null ? Math.max(120, Math.min(1200, Math.round(heightNum))) : 320;
    pane.viewer.visuals[visId] = {
      id: visId,
      key: visKey,
      html: rawHtml,
      svg: rawSvg,
      css: typeof sec.css === 'string' ? sec.css : '',
      interactive: isInteractive,
      height: initHeight,
      drawers: drawerMap
    };
    var captionHtml = sec.caption ? '<div class="vis-caption">' + escapeHtml(sec.caption) + '</div>' : '';
    var hasSecDrawer = !!(sec.details || (Array.isArray(sec.files) && sec.files.length));
    var dKey = hasSecDrawer ? registerDrawer(pane, {
      kicker: sec.title || kickerFallback || '可视化说明',
      title: sec.title || '完整详情',
      tags: Array.isArray(sec.tags) ? sec.tags : [],
      summary: sec.caption || '',
      details: sec.details || '',
      files: sec.files || []
    }) : '';
    var footHtml = dKey
      ? '<div class="vis-foot"><button type="button" class="ghost-btn" data-drawer="' + dKey + '">查看完整详情 →</button></div>'
      : '';
    var inner = isInteractive
      ? '<iframe class="vis-iframe" data-vis-id="' + escapeAttr(visId) + '" data-vis-key="' + escapeAttr(visKey) + '" sandbox="allow-scripts" referrerpolicy="no-referrer" style="height:' + initHeight + 'px" title="' + escapeAttr(sec.title || '自定义可视化') + '"></iframe>'
      : '<div class="vis-host" data-vis-id="' + escapeAttr(visId) + '" data-vis-key="' + escapeAttr(visKey) + '"></div>';
    return '<div class="vis-card"' + (sec.bleed ? ' data-bleed="true"' : '') + '>' +
      captionHtml + inner + footHtml +
    '</div>';
  }

  function mountVisuals(pane) {
    if (!pane || !pane.canvasRoot || !pane.viewer || !pane.viewer.visuals) return;
    var pt = pane.viewer.projectTheme || resolveProjectTheme(pane.viewer.project, pane.viewer.explicitAccent, app.theme);
    $$('.vis-host[data-vis-id]', pane.canvasRoot).forEach(function (host) {
      var spec = pane.viewer.visuals[host.dataset.visId];
      if (!spec) return;
      var cleaned = sanitizeVisualHtml((spec.html || '') + (spec.svg ? ('\n' + spec.svg) : ''));
      var baseCss =
        ':host{display:block;color:var(--fg);font-family:inherit;line-height:1.55;}' +
        '*,*::before,*::after{box-sizing:border-box;}' +
        'svg{max-width:100%;height:auto;display:block;}' +
        '[data-vr-drawer],[data-drawer]{cursor:pointer;transition:transform .14s ease,border-color .14s ease,box-shadow .14s ease;}' +
        '[data-vr-drawer]:focus-visible,[data-drawer]:focus-visible{outline:2px solid var(--accent);outline-offset:2px;}';
      var cssList = [baseCss];
      var authorCss = sanitizeVisualCss(spec.css || '');
      if (authorCss.trim()) cssList.push(authorCss);
      cleaned.styles.forEach(function (st) { if (st.trim()) cssList.push(st); });
      var sr = host.shadowRoot || (host.attachShadow ? host.attachShadow({ mode: 'open' }) : null);
      if (!sr) {
        host.innerHTML = cleaned.html;
        return;
      }
      sr.innerHTML = '';
      var styleEl = document.createElement('style');
      styleEl.textContent = cssList.join('\n');
      sr.appendChild(styleEl);
      var box = document.createElement('div');
      box.className = 'vr-vis-root';
      box.innerHTML = cleaned.html;
      sr.appendChild(box);
      Array.prototype.slice.call(box.querySelectorAll('[data-vr-drawer],[data-drawer]')).forEach(function (el) {
        if (!/^(BUTTON|A)$/.test(el.tagName)) {
          if (!el.hasAttribute('tabindex')) el.setAttribute('tabindex', '0');
          if (!el.hasAttribute('role')) el.setAttribute('role', 'button');
        }
      });
      function openFromTarget(target) {
        var el = target && target.closest ? target.closest('[data-vr-drawer],[data-drawer]') : null;
        if (!el) return;
        var key = el.getAttribute('data-vr-drawer') || el.getAttribute('data-drawer');
        if (!key) return;
        var payload = spec.drawers[key] || pane.viewer.drawer[key];
        if (payload) {
          var sameKeyEls = Array.prototype.slice.call(sr.querySelectorAll('[data-vr-drawer],[data-drawer]')).filter(function (node) {
            return (node.getAttribute('data-vr-drawer') || node.getAttribute('data-drawer')) === key;
          });
          var keyIdx = sameKeyEls.indexOf(el);
          openDrawer(payload, {
            kind: 'shadow',
            paneName: pane.name,
            visKey: host.dataset.visKey || spec.key || '',
            visId: host.dataset.visId || '',
            key: key,
            keyIdx: keyIdx >= 0 ? keyIdx : 0
          });
        }
      }
      sr.addEventListener('click', function (ev) { openFromTarget(ev.target); });
      sr.addEventListener('keydown', function (ev) {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        var el = ev.target && ev.target.closest ? ev.target.closest('[data-vr-drawer],[data-drawer]') : null;
        if (!el) return;
        ev.preventDefault();
        openFromTarget(el);
      });
    });
    $$('.vis-iframe[data-vis-id]', pane.canvasRoot).forEach(function (frame) {
      var spec = pane.viewer.visuals[frame.dataset.visId];
      if (!spec) return;
      var tok = makeVisualToken();
      if (!Array.isArray(pane.viewer.visualTokens)) pane.viewer.visualTokens = [];
      pane.viewer.visualTokens.push(tok);
      visualIframeRegistry[tok] = { pane: pane, iframe: frame, drawers: spec.drawers, visKey: frame.dataset.visKey || spec.key || '' };
      frame.addEventListener('load', function () { postArtifactTheme(pane); });
      frame.srcdoc = buildVisualIframeSrcdoc(spec, pt, tok);
    });
  }

  function handleVisualBridgeMessage(ev) {
    var msg = ev && ev.data;
    if (!msg || typeof msg !== 'object' || typeof msg.token !== 'string') return;
    var entry = visualIframeRegistry[msg.token];
    if (!entry || !entry.iframe || !entry.iframe.isConnected || ev.source !== entry.iframe.contentWindow) return;
    if (entry.pane && entry.pane.el && entry.pane.el.hidden) return;
    if (msg.type === 'vr-visual-ready') {
      postArtifactTheme(entry.pane);
    } else if (msg.type === 'vr-visual-resize') {
      var h = parseFiniteNum(msg.height);
      if (h !== null && h >= 0) {
        if (h === 0 && entry.iframe.closest && entry.iframe.closest('[hidden]')) return;
        entry.iframe.style.height = Math.max(120, Math.min(1200, Math.ceil(h))) + 'px';
      }
    } else if (msg.type === 'vr-visual-drawer' && typeof msg.key === 'string') {
      var payload = entry.drawers[msg.key] || (entry.pane && entry.pane.viewer && entry.pane.viewer.drawer[msg.key]);
      if (payload) {
        openDrawer(payload, {
          kind: 'iframe',
          token: msg.token,
          paneName: entry.pane ? entry.pane.name : '',
          visKey: entry.visKey || '',
          key: msg.key
        });
      }
    }
  }

  function renderProse(pane, sec) {
    var text = '';
    if (typeof sec.content === 'string') text = sec.content;
    else if (typeof sec.markdown === 'string') text = sec.markdown;
    else if (typeof sec.text === 'string') text = sec.text;
    else if (typeof sec.prose === 'string') text = sec.prose;
    if (!text.trim()) return '';
    return '<div class="prose-card markdown-body"' +
      (sec.tone ? ' data-tone="' + escapeAttr(sec.tone) + '"' : '') + '>' +
      renderMarkdown(text) + '</div>';
  }

  function renderSectionBody(pane, sec) {
    if (!sec || typeof sec !== 'object') return null;
    var type = sec.type;
    if (!type) {
      if (sec.nodes) type = 'graph';
      else if (sec.tabs) type = 'explorer';
      else if (sec.bars) type = 'bars';
      else if (sec.cards) type = 'bento';
      else if (sec.steps) type = 'steps';
      else if (sec.kpis) type = 'kpis';
      else if (sec.columns && sec.rows) type = 'table';
      else if (sec.chart_type || sec.subtype || ((sec.matrix || sec.cells) && sec.x_labels)) type = 'chart';
      else if (typeof sec.html === 'string' || typeof sec.svg === 'string') type = 'visual';
      else if (sec.items) type = 'comparison';
      else if (typeof sec.prose === 'string' || typeof sec.markdown === 'string') type = 'prose';
    }
    var body = '';
    if (type === 'kpis') body = renderKpis(sec);
    else if (type === 'graph') body = renderGraph(pane, sec);
    else if (type === 'comparison') body = renderComparison(pane, sec);
    else if (type === 'bento') body = renderBento(pane, sec);
    else if (type === 'steps') body = renderSteps(pane, sec);
    else if (type === 'explorer') body = renderExplorer(pane, sec);
    else if (type === 'bars') body = renderBars(pane, sec);
    else if (type === 'visual' || type === 'html' || type === 'svg') { type = 'visual'; body = renderVisual(pane, sec); }
    else if (type === 'table') body = renderTable(pane, sec);
    else if (type === 'chart') body = renderChart(pane, sec);
    else if (type === 'prose') body = renderProse(pane, sec);
    else return null;
    if (!body) return null;
    return { type: type, body: body };
  }

  function renderSection(pane, sec, numLabel, domId) {
    var res = renderSectionBody(pane, sec);
    if (!res) return '';
    var span = Number(sec.span) === 1 ? 1 : 2;
    var numHtml = numLabel ? '<span class="cv-sec-num">' + escapeHtml(numLabel) + '</span>' : '';
    var title = sec.title ? '<div class="cv-sec-title" tabindex="-1">' + numHtml + '<span>' + escapeHtml(sec.title) + '</span></div>' : '';
    var idAttr = domId ? ' id="' + escapeAttr(domId) + '"' : '';
    return '<section class="cv-section"' + idAttr + ' data-type="' + escapeAttr(res.type) + '" data-span="' + span + '">' + title + res.body + '</section>';
  }

  function renderCanvas(pane) {
    var root = pane.canvasRoot;
    var data = pane.viewer.canvasData;
    clearPaneVisualTokens(pane);
    if (!data) {
      root.innerHTML = '<div class="empty" style="height:60vh">还没有内容。让 Agent 发布一条回复即可在此看到。</div>';
      return;
    }
    if (pane.viewer.subview === 'raw') {
      root.innerHTML = '<pre class="raw-json">' + escapeHtml(JSON.stringify(data, null, 2)) + '</pre>';
      return;
    }
    pane.viewer.drawer = {};
    pane.viewer.drawerSeq = 0;
    pane.viewer.tables = {};
    pane.viewer.tableSeq = 0;
    pane.viewer.charts = {};
    pane.viewer.chartSeq = 0;
    pane.viewer.explorerSeq = 0;
    pane.viewer.visuals = Object.create(null);
    pane.viewer.visualSeq = 0;
    pane.viewer.visualKeyCounts = Object.create(null);
    var html = '';
    if (data.headline) html += '<h1 class="canvas-headline">' + escapeHtml(data.headline) + '</h1>';
    if (data.deck) html += '<p class="canvas-deck">' + escapeHtml(data.deck) + '</p>';
    if (data.badges.length) {
      html += '<div class="badges">' + data.badges.map(function (b) {
        var text = typeof b === 'string' ? b : (b && (b.text || b.label)) || '';
        var tone = (b && b.tone) || '';
        return '<span class="badge" data-tone="' + escapeAttr(tone) + '">' + escapeHtml(text) + '</span>';
      }).join('') + '</div>';
    }
    var tocItems = [];
    var sectionsHtml = '';
    if (!data.sections.length) {
      sectionsHtml = '<div class="cv-section"><div class="empty" style="height:200px">画布为空：请提供 sections / nodes / cards。</div></div>';
    } else {
      var seqNum = 0;
      data.sections.forEach(function (sec, idx) {
        var res = renderSectionBody(pane, sec);
        if (!res) return;
        var numLabel = '';
        var domId = 'cv-sec-' + pane.name + '-' + idx;
        if (sec && typeof sec === 'object' && sec.title) {
          seqNum += 1;
          numLabel = (seqNum < 10 ? '0' : '') + seqNum;
          tocItems.push({ num: numLabel, title: sec.title, id: domId });
        }
        var span = Number(sec.span) === 1 ? 1 : 2;
        var numHtml = numLabel ? '<span class="cv-sec-num">' + escapeHtml(numLabel) + '</span>' : '';
        var title = sec.title ? '<div class="cv-sec-title" tabindex="-1">' + numHtml + '<span>' + escapeHtml(sec.title) + '</span></div>' : '';
        sectionsHtml += '<section class="cv-section" id="' + escapeAttr(domId) + '" data-type="' + escapeAttr(res.type) + '" data-span="' + span + '">' + title + res.body + '</section>';
      });
    }
    var showToc = data.toc === true || (data.toc !== false && tocItems.length >= 3);
    if (showToc && tocItems.length) {
      html += '<nav class="canvas-toc" aria-label="画布导航">' + tocItems.map(function (item, i) {
        return '<button type="button" class="canvas-toc-pill' + (i === 0 ? ' active' : '') + '" data-target="' + escapeAttr(item.id) + '">' +
          '<span class="canvas-toc-num">' + escapeHtml(item.num) + '</span>' +
          '<span>' + escapeHtml(item.title) + '</span>' +
        '</button>';
      }).join('') + '</nav>';
    }
    html += '<div class="cv-sections">' + sectionsHtml + '</div>';
    root.innerHTML = html;
    wrapTables(root);
    markExternalLinks(root);
    bindCanvasToc(pane);
    bindExplorers(pane);
    mountVisuals(pane);
    bindGraphHover(pane);
    bindGraphTools(pane);
    bindTables(pane);
    bindCharts(pane);
    requestAnimationFrame(function () { fitGraphs(pane); });
  }

  function neighbors(startId, adj) {
    var seen = {};
    var stack = [startId];
    while (stack.length) {
      var cur = stack.pop();
      (adj[cur] || []).forEach(function (nxt) {
        if (!seen[nxt]) { seen[nxt] = true; stack.push(nxt); }
      });
    }
    return seen;
  }

  var GRAPH_MIN_SCALE = 0.35;
  var GRAPH_MAX_SCALE = 2.5;

  /* transform: scale() 缩放：容器撑开缩放后的宽高，避免出界与被裁切 */
  function applyGraphScale(wrap, scale) {
    var inner = $('.graph-inner', wrap);
    var box = $('.graph-scale-box', wrap);
    if (!inner || !box) return;
    var w = parseFloat(wrap.dataset.w) || 1;
    var h = parseFloat(wrap.dataset.h) || 1;
    var s = Math.max(GRAPH_MIN_SCALE, Math.min(GRAPH_MAX_SCALE, scale || 1));
    inner.style.transform = 'scale(' + s + ')';
    box.style.width = Math.round(w * s) + 'px';
    box.style.height = Math.round(h * s) + 'px';
    wrap.dataset.scale = String(s);
    var block = wrap.parentNode;
    var zoom = block ? $('[data-role="zoom"]', block) : null;
    if (zoom) zoom.textContent = Math.round(s * 100) + '%';
  }

  function fitGraph(wrap) {
    var w = parseFloat(wrap.dataset.w) || 1;
    var avail = wrap.clientWidth - 2;
    var s = avail > 120 ? Math.min(1, avail / w) : 1;
    applyGraphScale(wrap, Math.max(GRAPH_MIN_SCALE, s));
  }

  function fitGraphs(pane) {
    $$('.graph-wrap', pane.canvasRoot).forEach(function (wrap) {
      if (wrap.dataset.mode === 'manual') return;
      fitGraph(wrap);
    });
  }

  function bindGraphTools(pane) {
    $$('.graph-block', pane.canvasRoot).forEach(function (block) {
      var wrap = $('.graph-wrap', block);
      if (!wrap) return;
      $$('[data-gact]', block).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var act = btn.dataset.gact;
          if (act === 'fit') {
            wrap.dataset.mode = 'fit';
            fitGraph(wrap);
            return;
          }
          var cur = parseFloat(wrap.dataset.scale) || 1;
          wrap.dataset.mode = 'manual';
          if (act === 'reset') applyGraphScale(wrap, 1);
          else if (act === 'in') applyGraphScale(wrap, cur * 1.15);
          else if (act === 'out') applyGraphScale(wrap, cur / 1.15);
        });
      });
    });
  }

  function highlightGraph(wrap, startId) {
    var edges;
    try { edges = JSON.parse(wrap.dataset.edges || '[]'); }
    catch (err) { edges = []; }
    var nodes = $$('.g-node', wrap);
    var paths = $$('.g-edge', wrap);
    var pills = $$('.g-edge-pill', wrap);
    if (!startId) {
      nodes.forEach(function (n) { n.classList.remove('hl', 'dim'); });
      paths.forEach(function (p) { p.classList.remove('hl', 'dim'); });
      pills.forEach(function (p) { p.classList.remove('hl', 'dim'); });
      return;
    }
    var fwd = {};
    var rev = {};
    edges.forEach(function (e) {
      (fwd[e.from] = fwd[e.from] || []).push(e.to);
      (rev[e.to] = rev[e.to] || []).push(e.from);
    });
    var related = { };
    related[startId] = true;
    Object.keys(neighbors(startId, fwd)).forEach(function (k) { related[k] = true; });
    Object.keys(neighbors(startId, rev)).forEach(function (k) { related[k] = true; });

    nodes.forEach(function (n) {
      var id = n.dataset.node;
      var on = related[id] === true;
      n.classList.toggle('hl', on);
      n.classList.toggle('dim', !on);
    });
    paths.forEach(function (p) {
      var on = related[p.dataset.from] === true && related[p.dataset.to] === true;
      p.classList.toggle('hl', on);
      p.classList.toggle('dim', !on);
    });
    pills.forEach(function (p) {
      var on = related[p.dataset.from] === true && related[p.dataset.to] === true;
      p.classList.toggle('hl', on);
      p.classList.toggle('dim', !on);
    });
  }

  function bindGraphHover(pane) {
    $$('.graph-wrap', pane.canvasRoot).forEach(function (wrap) {
      $$('.g-node', wrap).forEach(function (node) {
        node.addEventListener('mouseenter', function () { highlightGraph(wrap, node.dataset.node); });
        node.addEventListener('mouseleave', function () { highlightGraph(wrap, null); });
      });
    });
  }

  /* ---------- 文档装载 ---------- */

  function boardStatusPillHtml(doc) {
    var health = RailTreeCore.computeBoardHealth(doc, Date.now());
    var count = Number(doc.update_count) || 0;
    var epoch = Number(doc.updated_epoch) || 0;
    var meta = '#' + count + ' · ' + RailTreeCore.formatAgeShort(health.ageSec);
    if (health.ttlSec > 0) meta += ' · TTL ' + health.ttlSec + 's';
    return '<span class="board-status-pill" data-health="' + health.state +
      '" data-epoch="' + epoch + '" data-updated="' + escapeAttr(doc.updated_at || '') +
      '" data-ttl="' + health.ttlSec +
      '" data-hint="' + escapeAttr(doc.status_hint || '') + '" data-count="' + count + '">' +
      health.label + '</span>' +
      '<span class="board-status-meta">' + escapeHtml(meta) + '</span>';
  }

  function setPaneHeader(pane, doc, hasContent) {
    var title = doc.title || '未命名回复';
    pane.docTitle.textContent = title;
    if (pane.name === 'primary') {
      var projEl = $('#crumb-proj');
      if (projEl) projEl.textContent = pane.viewer.project || 'Visual Reply';
    }
    var fullMeta = doc.updated_at ? '更新于 ' + fmtTime(doc.updated_at) : '等待发布';
    if (doc.session_label) fullMeta = doc.session_label + ' · ' + fullMeta;
    if (doc.kind === 'history') fullMeta = '历史记录 · ' + fmtTime(doc.updated_at);
    if (hasContent) fullMeta += ' · ' + String(doc.content || '').length + ' 字符 · ' + String(doc.format || 'md').toUpperCase();
    if (pane.name === 'primary') {
      var metaEl = $('#more-meta');
      if (metaEl) metaEl.textContent = fullMeta;
    }
    if (doc.kind === 'board') {
      pane.docSub.innerHTML = boardStatusPillHtml(doc);
      if (pane.name === 'primary') updateDocumentTitle();
      return;
    }
    pane.docSub.textContent = doc.updated_at ? fmtTime(doc.updated_at) : '';
    if (pane.name === 'primary') updateDocumentTitle();
  }

  /* 单一渲染入口：主窗格与分屏窗格共用同一套画布 / Markdown / Artifact 逻辑 */
  function renderIntoPane(pane, doc, opts) {
    opts = opts || {};
    var v = pane.viewer;
    v.content = doc.content || '';
    v.format = doc.format || 'md';
    v.title = doc.title || '';
    v.currentFile = doc.filename || null;
    v.artifactKey = '';
    v.artifactSrc = '';
    v.canvasData = null;
    clearPaneVisualTokens(pane);
    v.drawer = {};
    v.drawerSeq = 0;
    v.seq = Number(doc.seq) || 0;
    v.mtime = doc.mtime || 0;
    if (doc.kind === 'board') {
      v.sessionId = '';
      v.replyId = '';
      pane.sessionId = '';
      pane.replyId = '';
      pane.boardId = doc.board_id || '';
    } else {
      v.sessionId = doc.session_id || pane.sessionId || '';
      v.replyId = doc.reply_id || '';
      if (v.sessionId) pane.sessionId = v.sessionId;
      pane.replyId = v.replyId;
      pane.boardId = '';
    }
    pane.viewingHistory = !!opts.history;

    var hasContent = !!(v.content && v.content.trim());
    var mode = v.format;
    if (mode === 'json') {
      if (!hasContent) {
        mode = 'md';
      } else {
        try {
          var parsed = JSON.parse(v.content);
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            v.canvasData = normalizeCanvas(parsed);
            mode = 'canvas';
          } else {
            mode = 'md';
          }
        } catch (err) {
          mode = 'md';
        }
      }
    }

    setMode(pane, mode, opts);
    v.project = resolvePaneProject(pane, doc);
    v.explicitAccent = (v.canvasData && v.canvasData.accent) ? v.canvasData.accent : '';
    applyPaneTheme(pane);
    setPaneHeader(pane, doc, hasContent);

    if (mode === 'md') {
      pane.empty.hidden = hasContent;
      pane.content.hidden = !hasContent;
      if (hasContent) {
        renderReading(pane, v.content);
        renderMindmap(pane, v.content);
      } else {
        pane.content.innerHTML = '';
      }
    }
    applySubview(pane, opts);
  }
  /* ---------- 会话栏 / 未读 ---------- */

  function saveSeen() {
    try { localStorage.setItem('vr.lastSeen', JSON.stringify(app.lastSeen)); } catch (err) { /* ignore */ }
  }

  function markSeen(sessionId, seq) {
    if (!sessionId) return;
    var current = Number(app.lastSeen[sessionId] || 0);
    if (Number(seq || 0) > current) {
      app.lastSeen[sessionId] = Number(seq || 0);
      saveSeen();
      renderRail();
    }
  }

  function unreadCount(session) {
    var seen = Number(app.lastSeen[session.id] || 0);
    if (Number(session.seq || 0) <= seen) return 0;
    var rows = app.replies[session.id];
    if (rows && rows.length) {
      var unread = rows.filter(function (r) { return Number(r.seq || 0) > seen; }).length;
      if (unread) return unread;
    }
    return 1;
  }

  function totalUnread() {
    var total = 0;
    app.sessions.forEach(function (s) { total += unreadCount(s); });
    return total;
  }

  /* 标题栏显示跨会话未读总数：(N) 标题 · Visual Reply */
  function updateDocumentTitle() {
    var base = panes.primary.viewer.title || '';
    var unread = totalUnread();
    var prefix = unread > 0 ? '(' + unread + ') ' : '';
    document.title = base ? prefix + base + ' · Visual Reply' : prefix + 'Visual Reply';
    syncRailToggleBadge();
  }

  function railEmpty(text) {
    var box = document.createElement('div');
    box.className = 'rail-empty';
    box.textContent = text;
    return box;
  }

  function railButton(label, title, onClick) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = label;
    btn.title = title;
    btn.addEventListener('click', onClick);
    return btn;
  }

  function saveRailState() {
    try {
      localStorage.setItem('vr.collapsedGroups', JSON.stringify(app.collapsedGroups));
      localStorage.setItem('vr.expandedSessions', JSON.stringify(app.expandedSessions));
    } catch (err) { /* ignore */ }
  }

  function railProjectKey(session) {
    return String((session && session.project) || 'workspace').trim() || 'workspace';
  }

  function railGroupKey(session) {
    return session.pinned ? '__pinned__' : railProjectKey(session);
  }

  /* 显式展开状态优先；未记录时只有当前焦点会话默认展开。 */
  function isSessionExpanded(sessionId) {
    if (Object.prototype.hasOwnProperty.call(app.expandedSessions, sessionId)) {
      return !!app.expandedSessions[sessionId];
    }
    return panes.primary.sessionId === sessionId;
  }

  function railGroupHead(group, pinned) {
    var collapsed = !!app.collapsedGroups[group.key];
    var head = document.createElement('button');
    head.type = 'button';
    head.className = 'rail-group-head';
    head.dataset.groupKey = group.key;
    head.setAttribute('aria-expanded', String(!collapsed));

    var chevron = document.createElement('span');
    chevron.className = 'rail-chevron';
    chevron.textContent = collapsed ? '▸' : '▾';
    head.appendChild(chevron);

    if (!pinned && group.label) {
      var projTheme = resolveProjectTheme(group.label, '', app.theme);
      var projDot = document.createElement('span');
      projDot.className = 'rail-proj-dot';
      projDot.style.background = projTheme.accent;
      projDot.title = '项目主题色：' + projTheme.key;
      head.appendChild(projDot);
    }

    var label = document.createElement('span');
    label.className = 'rail-group-label';
    label.textContent = pinned ? '★ ' + group.label : group.label;
    head.appendChild(label);

    var count = document.createElement('span');
    count.className = 'rail-group-count';
    count.textContent = String(group.sessions.length + ((group.boards || []).length));
    head.appendChild(count);

    if (group.unreadTotal > 0) {
      var unread = document.createElement('span');
      unread.className = 'rail-group-unread';
      unread.textContent = group.unreadTotal > 9 ? '9+' : String(group.unreadTotal);
      unread.title = group.unreadTotal + ' 条未读';
      head.appendChild(unread);
    }

    head.addEventListener('click', function () {
      if (collapsed) delete app.collapsedGroups[group.key];
      else app.collapsedGroups[group.key] = true;
      saveRailState();
      renderRail();
    });
    return head;
  }

  function railReplyHint(text) {
    var hint = document.createElement('div');
    hint.className = 'rail-reply-hint';
    hint.textContent = text;
    return hint;
  }

  function sessionReplies(session) {
    var box = document.createElement('div');
    box.className = 'rail-replies';
    box.setAttribute('role', 'group');
    box.dataset.sid = session.id;

    var rows = app.replies[session.id];
    if (!rows) {
      box.appendChild(railReplyHint('加载回复中…'));
      if (!app.loadingReplies[session.id]) {
        loadSessionReplies(session.id, false).then(function () { renderRail(); });
      }
      return box;
    }

    var ordered = RailTreeCore.sortRepliesDesc(rows);
    if (!ordered.length) {
      box.appendChild(railReplyHint('暂无回复'));
      return box;
    }

    var total = ordered.length;
    ordered.forEach(function (row, index) {
      var number = total - index;
      var unread = Number(row.seq || 0) > Number(app.lastSeen[session.id] || 0);

      var item = document.createElement('div');
      item.className = 'rail-reply';
      item.dataset.sid = session.id;
      item.dataset.rid = row.reply_id;
      item.dataset.active = String(
        panes.primary.sessionId === session.id && panes.primary.replyId === row.reply_id);
      item.dataset.unread = String(unread);
      item.setAttribute('role', 'treeitem');
      item.setAttribute('aria-level', '3');
      item.tabIndex = 0;
      item.title = '#' + number + ' · ' + (row.title || row.reply_id || '');

      var num = document.createElement('span');
      num.className = 'rail-reply-num';
      num.textContent = '#' + number;
      item.appendChild(num);

      var main = document.createElement('span');
      main.className = 'rail-reply-main';
      var line = document.createElement('span');
      line.className = 'rail-reply-line';
      var title = document.createElement('span');
      title.className = 'rail-reply-title';
      title.textContent = row.title || row.reply_id || '未命名回复';
      line.appendChild(title);
      if (index === 0) {
        var tag = document.createElement('span');
        tag.className = 'rail-reply-tag';
        tag.textContent = '最新';
        line.appendChild(tag);
      }
      main.appendChild(line);
      var meta = document.createElement('span');
      meta.className = 'rail-reply-meta';
      meta.textContent = String(row.format || 'md').toUpperCase() +
        ' · ' + fmtTime(row.updated_at || row.created_at);
      main.appendChild(meta);
      item.appendChild(main);

      if (unread) {
        var dot = document.createElement('span');
        dot.className = 'rail-reply-unread';
        dot.title = '未读';
        item.appendChild(dot);
      }

      function openReply(ev) {
        if (ev) ev.stopPropagation();
        closeDrawer();
        closeRailIfCompact();
        if (panes.primary.sessionId === session.id) {
          loadReply(panes.primary, session.id, row.reply_id);
        } else {
          focusSession(session.id, { reply: row.reply_id });
        }
      }
      item.addEventListener('click', openReply);
      item.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          openReply(ev);
        }
      });
      box.appendChild(item);
    });
    return box;
  }

  function sessionTreeNode(session, opts) {
    opts = opts || {};
    var inPinned = !!opts.inPinned;
    var expanded = isSessionExpanded(session.id);

    var node = document.createElement('div');
    node.className = 'rail-node';
    node.dataset.sid = session.id;

    var card = document.createElement('div');
    card.className = 'rail-card';
    card.dataset.sid = session.id;
    card.dataset.active = String(panes.primary.sessionId === session.id);
    card.setAttribute('role', 'treeitem');
    card.setAttribute('aria-level', '2');
    card.setAttribute('aria-expanded', String(expanded));
    card.tabIndex = 0;
    card.title = session.label + (session.project ? ' · ' + session.project : '');

    var accent = document.createElement('span');
    accent.className = 'rail-accent';
    var projAccent = session.project ? resolveProjectTheme(session.project, '', app.theme).accent : '';
    accent.style.background = projAccent || session.color || 'var(--accent)';
    card.appendChild(accent);

    var caret = document.createElement('button');
    caret.type = 'button';
    caret.className = 'rail-caret';
    caret.textContent = expanded ? '▾' : '▸';
    caret.title = expanded ? '收起回复' : '展开回复';
    caret.setAttribute('aria-label', (expanded ? '收起 ' : '展开 ') + (session.label || session.id));
    caret.addEventListener('click', function (ev) {
      ev.stopPropagation();
      app.expandedSessions[session.id] = !isSessionExpanded(session.id);
      saveRailState();
      if (!app.replies[session.id]) {
        loadSessionReplies(session.id, false).then(function () { renderRail(); });
      }
      renderRail();
    });
    card.appendChild(caret);

    var main = document.createElement('div');
    main.className = 'rail-main';
    var top = document.createElement('div');
    top.className = 'rail-top';
    var label = document.createElement('span');
    label.className = 'rail-label';
    label.textContent = inPinned
      ? (session.label || session.id)
      : RailTreeCore.stripProjectPrefix(session);
    top.appendChild(label);
    if (inPinned && session.project) {
      var pill = document.createElement('span');
      var pillTheme = resolveProjectTheme(session.project, '', app.theme);
      pill.className = 'rail-project-pill';
      pill.textContent = session.project;
      pill.title = session.project;
      pill.style.color = pillTheme.accent;
      pill.style.borderColor = pillTheme.soft;
      pill.style.background = pillTheme.soft;
      top.appendChild(pill);
    }
    if (session.client) {
      var client = document.createElement('span');
      client.className = 'rail-client';
      client.textContent = session.client;
      top.appendChild(client);
    }
    var sub = document.createElement('div');
    sub.className = 'rail-sub';
    var timeTxt = session.updated_at ? fmtTime(session.updated_at) : '';
    sub.textContent = (session.last_title || '暂无回复') + (timeTxt ? ' · ' + timeTxt : '');
    var meta = document.createElement('div');
    meta.className = 'rail-meta';
    meta.textContent = (session.reply_count || 0) + ' 条 · ' + timeTxt;
    main.appendChild(top);
    main.appendChild(sub);
    main.appendChild(meta);
    card.appendChild(main);

    var unread = unreadCount(session);
    if (unread) {
      var badge = document.createElement('span');
      badge.className = 'rail-unread';
      badge.textContent = unread > 9 ? '9+' : String(unread);
      card.appendChild(badge);
    }

    var actions = document.createElement('div');
    actions.className = 'rail-actions';
    actions.appendChild(railButton(session.pinned ? '★' : '☆', session.pinned ? '取消置顶' : '置顶', function (ev) {
      ev.stopPropagation();
      togglePin(session);
    }));
    actions.appendChild(railButton('改', '重命名会话', function (ev) {
      ev.stopPropagation();
      renameSession(session);
    }));
    actions.appendChild(railButton('◫', '在分屏中打开', function (ev) {
      ev.stopPropagation();
      closeRailIfCompact();
      openSplit(session.id);
    }));
    card.appendChild(actions);

    function openSession(ev) {
      if (ev) ev.stopPropagation();
      closeRailIfCompact();
      focusSession(session.id);
    }
    card.addEventListener('click', openSession);
    card.addEventListener('keydown', function (ev) {
      if (ev.target !== card) return;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        openSession(ev);
      }
    });
    node.appendChild(card);

    if (expanded) node.appendChild(sessionReplies(session));
    return node;
  }

  /* 实时面板卡片：健康点 + 📊 + 标题 + #更新次数 · 新鲜度 + 健康标签 */
  function railBoardCard(board, opts) {
    opts = opts || {};
    var health = RailTreeCore.computeBoardHealth(board, Date.now());
    var card = document.createElement('div');
    card.className = 'rail-board';
    card.dataset.boardId = board.id;
    card.dataset.epoch = String(Number(board.updated_epoch) || 0);
    card.dataset.updated = String(board.updated_at || '');
    card.dataset.ttl = String(Number(board.ttl_sec) || 0);
    card.dataset.hint = String(board.status_hint || '');
    card.dataset.count = String(Number(board.update_count) || 0);
    card.dataset.active = String(panes.primary.boardId === board.id);
    card.setAttribute('role', 'treeitem');
    card.tabIndex = 0;

    var dot = document.createElement('span');
    dot.className = 'rail-board-dot';
    dot.dataset.health = health.state;
    dot.title = health.label;
    card.appendChild(dot);

    var icon = document.createElement('span');
    icon.className = 'rail-board-icon';
    icon.textContent = '📊';
    card.appendChild(icon);

    var main = document.createElement('div');
    main.className = 'rail-board-main';
    var line = document.createElement('div');
    line.className = 'rail-board-line';
    var title = document.createElement('span');
    title.className = 'rail-board-title';
    title.textContent = opts.inPinned
      ? (board.label || board.id)
      : RailTreeCore.stripProjectPrefix(board);
    line.appendChild(title);
    var pill = document.createElement('span');
    pill.className = 'rail-board-pill';
    pill.dataset.health = health.state;
    pill.textContent = health.label;
    line.appendChild(pill);
    main.appendChild(line);
    var meta = document.createElement('div');
    meta.className = 'rail-board-meta';
    meta.textContent = '#' + (Number(board.update_count) || 0) + ' · ' +
      RailTreeCore.formatAgeShort(health.ageSec);
    main.appendChild(meta);
    card.appendChild(main);

    var actions = document.createElement('div');
    actions.className = 'rail-actions';
    actions.appendChild(railButton(board.pinned ? '★' : '☆', board.pinned ? '取消置顶' : '置顶', function (ev) {
      ev.stopPropagation();
      toggleBoardPin(board);
    }));
    actions.appendChild(railButton('改', '重命名面板', function (ev) {
      ev.stopPropagation();
      renameBoard(board);
    }));
    actions.appendChild(railButton('◫', '在分屏中打开', function (ev) {
      ev.stopPropagation();
      closeRailIfCompact();
      openSplit('board:' + board.id);
    }));
    card.appendChild(actions);

    function openBoard(ev) {
      if (ev) ev.stopPropagation();
      closeRailIfCompact();
      focusBoard(board.id);
    }
    card.addEventListener('click', openBoard);
    card.addEventListener('keydown', function (ev) {
      if (ev.target !== card) return;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        openBoard(ev);
      }
    });
    return card;
  }

  function railGroup(group, pinned) {
    var wrap = document.createElement('section');
    wrap.className = 'rail-group' + (pinned ? ' rail-group-pinned' : '');
    wrap.dataset.groupKey = group.key;
    wrap.appendChild(railGroupHead(group, pinned));

    if (!app.collapsedGroups[group.key]) {
      var body = document.createElement('div');
      body.className = 'rail-group-body';
      body.setAttribute('role', 'group');
      (group.boards || []).forEach(function (board) {
        body.appendChild(railBoardCard(board, { inPinned: pinned }));
      });
      group.sessions.forEach(function (session) {
        body.appendChild(sessionTreeNode(session, { inPinned: pinned }));
      });
      wrap.appendChild(body);
    }
    return wrap;
  }

  function syncRailFoldButton(tree, isFeed) {
    var btn = $('#rail-fold-all');
    if (!btn) return;
    if (isFeed || !tree) {
      btn.hidden = true;
      return;
    }
    var state = RailTreeCore.inspectTreeFoldState(
      tree, app.collapsedGroups, app.expandedSessions, panes.primary.sessionId);
    if (state.nextAction === 'none') {
      btn.hidden = true;
      return;
    }
    btn.hidden = false;
    btn.dataset.action = state.nextAction;
    var labelText = state.nextAction === 'expand' ? '全部展开' : '全部折叠';
    var tipText = state.nextAction === 'expand' ? '一键展开全部项目分组' : '一键折叠全部项目分组与会话';
    btn.setAttribute('aria-label', labelText);
    btn.title = tipText;
    var labelEl = $('#rail-fold-label');
    if (labelEl) labelEl.textContent = labelText;
  }

  function toggleRailFoldAll() {
    if (app.railView === 'feed') return;
    var tree = RailTreeCore.buildRailTree(app.sessions, {
      filter: app.filter,
      unreadCountOf: unreadCount,
      boards: app.boards
    });
    var state = RailTreeCore.inspectTreeFoldState(
      tree, app.collapsedGroups, app.expandedSessions, panes.primary.sessionId);
    if (state.nextAction === 'none') return;
    var next = RailTreeCore.applyTreeFoldAll(
      tree, app.collapsedGroups, app.expandedSessions, state.nextAction);
    app.collapsedGroups = next.collapsedGroups;
    app.expandedSessions = next.expandedSessions;
    saveRailState();
    renderRail();
  }

  function renderRail() {
    updateDocumentTitle();
    var list = $('#rail-list');
    var feed = $('#feed-list');
    var isFeed = app.railView === 'feed';
    list.hidden = isFeed;
    feed.hidden = !isFeed;
    $('#rail-title').textContent = isFeed ? '全局时间线'
      : ('会话' + (app.sessions.length ? ' · ' + app.sessions.length : ''));

    if (isFeed) { syncRailFoldButton(null, true); renderFeed(); return; }

    list.innerHTML = '';
    var tree = RailTreeCore.buildRailTree(app.sessions, {
      filter: app.filter,
      unreadCountOf: unreadCount,
      boards: app.boards
    });
    syncRailFoldButton(tree, false);

    if (!tree.totalCount) {
      list.appendChild(railEmpty(app.sessions.length ? '没有符合筛选条件的会话' : '还没有会话。让 Agent 发布一条回复即可。'));
      return;
    }
    if (tree.pinned) list.appendChild(railGroup(tree.pinned, true));
    tree.projects.forEach(function (group) { list.appendChild(railGroup(group, false)); });
  }

  function renderFeed() {
    var box = $('#feed-list');
    fetchJSON('/api/feed?limit=60').then(function (data) {
      var items = data.items || [];
      box.innerHTML = '';
      if (!items.length) {
        box.appendChild(railEmpty('还没有跨会话记录。'));
        return;
      }
      items.forEach(function (item) {
        var row = document.createElement('div');
        row.className = 'feed-item';
        var seq = document.createElement('span');
        seq.className = 'feed-seq';
        seq.textContent = item.legacy ? 'v3' : '#' + (item.seq || 0);
        var main = document.createElement('div');
        main.className = 'feed-main';
        var title = document.createElement('div');
        title.className = 'feed-title';
        title.textContent = item.title || item.reply_id || item.filename || '未命名回复';
        var sub = document.createElement('div');
        sub.className = 'feed-sub';
        sub.textContent = (item.session_label || (item.legacy ? '历史归档' : '')) +
          ' · ' + String(item.format || 'md').toUpperCase() + ' · ' + fmtTime(item.updated_at);
        main.appendChild(title);
        main.appendChild(sub);
        row.appendChild(seq);
        row.appendChild(main);
        row.addEventListener('click', function () {
          closeRailIfCompact();
          if (item.legacy) loadLegacyHistory(item.filename);
          else focusSession(item.session_id, { reply: item.reply_id });
        });
        box.appendChild(row);
      });
    }).catch(function () {
      box.innerHTML = '';
      box.appendChild(railEmpty('全局时间线加载失败。'));
    });
  }

  function setRailView(view) {
    app.railView = view;
    $('#feed-btn').textContent = view === 'feed' ? '返回会话列表' : '全局时间线';
    renderRail();
  }

  function isCompactViewport() {
    return !!(typeof window !== 'undefined' && window.matchMedia &&
      window.matchMedia('(max-width: 900px)').matches);
  }

  function readSavedRailPref() {
    if (desktopRailPref === '0' || desktopRailPref === '1') return desktopRailPref;
    var raw = typeof safeStorageGet === 'function' ? safeStorageGet('vr.rail') : null;
    if (raw === '0' || raw === '1') {
      desktopRailPref = raw;
      return raw;
    }
    return desktopRailPref;
  }

  function syncRailToggleBadge() {
    var dot = $('#rail-toggle-dot');
    if (!dot) return;
    var rail = $('#session-rail');
    var closed = !!(rail && rail.dataset.open === 'false');
    var unread = typeof totalUnread === 'function' ? totalUnread() : 0;
    dot.hidden = !(closed && unread > 0);
  }

  function closeRailIfCompact() {
    if (!isCompactViewport()) return;
    var rail = $('#session-rail');
    if (rail && rail.dataset.open !== 'false') setRailOpen(false, false);
  }

  function refitPanes() {
    clearTimeout(refitPanes._t);
    refitPanes._t = setTimeout(function () {
      fitGraphs(panes.primary);
      fitGraphs(panes.secondary);
      fitMindmap(panes.primary);
      fitMindmap(panes.secondary);
    }, 220);
  }

  /* 统一出口：DOM 状态、aria-expanded、悬浮重开/遮罩与焦点回收都在这里维护。 */
  function setRailOpen(open, persist) {
    var next = Boolean(open);
    var compact = isCompactViewport();
    var rail = $('#session-rail');
    var shell = $('#shell');
    var stage = $('#stage');
    var toggleBtn = $('#rail-toggle');
    var reopenBtn = $('#rail-reopen');
    var backdrop = $('#rail-backdrop');
    var prevOpen = !rail || rail.dataset.open !== 'false';
    var layout = RailTreeCore.resolveRailLayout({
      savedPref: next ? '1' : '0',
      isCompact: compact,
      compactOpen: next
    });
    if (!next && rail && document.activeElement && rail.contains(document.activeElement)) {
      if (toggleBtn && typeof toggleBtn.focus === 'function') toggleBtn.focus();
    }
    if (next && reopenBtn && document.activeElement === reopenBtn) {
      if (toggleBtn && typeof toggleBtn.focus === 'function') toggleBtn.focus();
    }
    if (rail) {
      rail.dataset.open = String(next);
      rail.dataset.overlay = String(layout.overlay);
      rail.inert = !next;
    }
    if (shell) {
      shell.dataset.railOpen = String(next);
      shell.dataset.railOverlay = String(layout.overlay);
    }
    if (stage) {
      stage.inert = layout.showBackdrop;
      if (layout.showBackdrop) stage.setAttribute('aria-hidden', 'true');
      else stage.removeAttribute('aria-hidden');
    }
    if (toggleBtn) {
      var label = next ? '收起会话栏' : '展开会话栏';
      toggleBtn.setAttribute('aria-expanded', String(next));
      toggleBtn.dataset.active = String(next);
      toggleBtn.setAttribute('aria-label', label);
      toggleBtn.title = label + ' (Ctrl+B / Ctrl+\\ / [)';
    }
    if (reopenBtn) {
      reopenBtn.hidden = !layout.showEdgeReopen;
      reopenBtn.inert = !layout.showEdgeReopen;
    }
    if (backdrop) {
      backdrop.hidden = !layout.showBackdrop;
    }
    if (layout.showBackdrop && !prevOpen && rail && !(document.activeElement && rail.contains(document.activeElement))) {
      var focusTarget = $('#rail-close') || rail;
      if (focusTarget && typeof focusTarget.focus === 'function') {
        try { focusTarget.focus({ preventScroll: true }); } catch (err) { focusTarget.focus(); }
      }
    }
    syncRailToggleBadge();
    if (persist !== false && !compact) {
      desktopRailPref = next ? '1' : '0';
      if (typeof safeStorageSet === 'function') safeStorageSet('vr.rail', desktopRailPref);
      else {
        try { localStorage.setItem('vr.rail', desktopRailPref); } catch (err) { /* ignore */ }
      }
    }
    if (persist !== false || (!compact && prevOpen !== next)) {
      refitPanes();
    }
  }

  function closeRail() {
    var rail = $('#session-rail');
    var open = !rail || rail.dataset.open !== 'false';
    var tr = RailTreeCore.transitionRailLayout({
      open: open,
      isCompact: isCompactViewport(),
      savedPref: readSavedRailPref()
    }, 'close');
    setRailOpen(tr.open, tr.persistPref !== null);
  }

  function toggleRail() {
    var rail = $('#session-rail');
    var open = !rail || rail.dataset.open !== 'false';
    var tr = RailTreeCore.transitionRailLayout({
      open: open,
      isCompact: isCompactViewport(),
      savedPref: readSavedRailPref()
    }, 'toggle');
    setRailOpen(tr.open, tr.persistPref !== null);
  }

  /* ---------- 数据加载 ---------- */

  function refreshSessions() {
    return fetchJSON('/api/sessions').then(function (data) {
      app.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      app.boards = Array.isArray(data.boards) ? data.boards : [];
      var seq = Number(data.seq || 0);
      if (seq > app.globalSeq) app.globalSeq = seq;
      app.latestSessionId = data.latest_session_id || app.latestSessionId;
      app.latestReplyId = data.latest_reply_id || app.latestReplyId;
      app.sessions.forEach(function (s) {
        if (!isSessionExpanded(s.id)) return;
        var rows = app.replies[s.id];
        var stale = !rows ||
          (s.reply_count && rows.length < s.reply_count) ||
          (s.seq && (!rows[0] || Number(rows[0].seq || 0) < Number(s.seq)));
        if (stale) {
          loadSessionReplies(s.id, true).then(function () { renderRail(); });
        }
      });
      renderRail();
      renderSplitSelect();
      return data;
    }).catch(function () { return null; });
  }

  function loadSessionReplies(sessionId, force) {
    if (!sessionId) return Promise.resolve([]);
    if (app.replies[sessionId] && !force) return Promise.resolve(app.replies[sessionId]);
    if (app.loadingReplies[sessionId]) return app.loadingReplies[sessionId];
    var job = fetchJSON('/api/sessions/' + encodeURIComponent(sessionId) + '/replies?limit=200')
      .then(function (data) {
        app.replies[sessionId] = Array.isArray(data.replies) ? data.replies : [];
        return app.replies[sessionId];
      })
      .catch(function () { return app.replies[sessionId] || []; })
      .then(function (rows) {
        delete app.loadingReplies[sessionId];
        return rows;
      });
    app.loadingReplies[sessionId] = job;
    return job;
  }

  function isPaneStale(pane, reqSeq) {
    if (!pane) return true;
    if (reqSeq !== pane.loadSeq) return true;
    if (pane.name === 'secondary') {
      if (pane.el && pane.el.hidden) return true;
      if (typeof splitVisible === 'function' && !splitVisible()) return true;
    }
    return false;
  }

  function loadReply(pane, sessionId, replyId, opts) {
    opts = opts || {};
    if (!sessionId || !replyId) return Promise.resolve(null);
    pane.loadSeq = (pane.loadSeq || 0) + 1;
    var reqSeq = pane.loadSeq;
    return fetchJSON('/api/sessions/' + encodeURIComponent(sessionId) + '/replies/' + encodeURIComponent(replyId))
      .then(function (data) {
        if (isPaneStale(pane, reqSeq)) return null;
        var reply = data.reply || {};
        var session = data.session || {};
        var doc = {
          format: reply.format || 'md',
          title: reply.title || '',
          content: data.content || '',
          updated_at: reply.updated_at || '',
          mtime: Date.now(),
          seq: reply.seq || 0,
          session_id: sessionId,
          reply_id: reply.reply_id || replyId,
          session_label: session.label || '',
          project: session.project || '',
          kind: 'session'
        };
        var isLatest = !!session.last_reply_id && session.last_reply_id === doc.reply_id;
        pane.sessionId = sessionId;
        renderIntoPane(pane, doc, { history: !isLatest });
        if (pane.name === 'primary') {
          if (isLatest) {
            markSeen(sessionId, doc.seq);
            $('#new-reply-banner').hidden = true;
            app.pendingBanner = null;
          }
          if (!opts.noUrl) writeUrl({ session: sessionId, reply: doc.reply_id, board: null });
          $('#back-btn').hidden = isLatest;
          refreshHistory();
        } else {
          renderSplitReplies();
        }
        renderRail();
        setStatus('online', '已同步 ' + clock());
        return data;
      })
      .catch(function (err) {
        if (isPaneStale(pane, reqSeq)) return null;
        setStatus('stale', '回复加载失败');
        toast('回复加载失败：' + err.message);
        return null;
      });
  }

  function loadGlobalLatest(pane) {
    pane.loadSeq = (pane.loadSeq || 0) + 1;
    var reqSeq = pane.loadSeq;
    return fetchJSON('/api/latest?_=' + Date.now()).then(function (data) {
      if (isPaneStale(pane, reqSeq)) return null;
      pane.sessionId = data.session_id || '';
      pane.boardId = '';
      pane.replyId = data.reply_id || '';
      pane.viewingHistory = false;
      renderIntoPane(pane, data, { history: false });
      $('#back-btn').hidden = true;
      setStatus('online', '已同步 ' + clock());
      refreshHistory();
      renderRail();
      return data;
    }).catch(function () {
      if (isPaneStale(pane, reqSeq)) return null;
      setStatus('offline', '连接中断，重试中');
      return null;
    });
  }

  function refreshLatestNow() {
    var pane = panes.primary;
    app.pendingBanner = null;
    $('#new-reply-banner').hidden = true;
    $('#back-btn').hidden = true;
    if (app.mode === 'lock' && pane.sessionId) {
      return loadSessionReplies(pane.sessionId, true).then(function (rows) {
        if (rows.length) return loadReply(pane, pane.sessionId, rows[0].reply_id);
        return loadGlobalLatest(pane);
      });
    }
    return loadGlobalLatest(pane);
  }

  function loadLegacyHistory(filename) {
    if (!filename) return Promise.resolve(null);
    return fetchJSON('/api/history/' + encodeURIComponent(filename)).then(function (data) {
      var pane = panes.primary;
      pane.sessionId = data.session_id || '';
      pane.boardId = '';
      pane.replyId = data.reply_id || '';
      pane.viewingHistory = true;
      renderIntoPane(pane, {
        format: data.format,
        title: data.title || filename,
        content: data.content || '',
        updated_at: data.updated_at,
        mtime: data.mtime || 0,
        seq: data.seq || 0,
        session_id: data.session_id || '',
        reply_id: data.reply_id || '',
        filename: filename,
        kind: 'history'
      }, { history: true });
      $('#back-btn').hidden = false;
      $('#new-reply-banner').hidden = true;
      setStatus('online', '浏览历史');
      return data;
    }).catch(function (err) {
      toast('历史记录加载失败：' + err.message);
      refreshHistory();
      return null;
    });
  }

  function refreshHistory() {
    var sel = $('#history-select');
    var previous = sel.value;
    var sessionId = panes.primary.sessionId;
    var keep = function () {
      var exists = Array.prototype.some.call(sel.options, function (o) { return o.value === previous; });
      sel.value = exists ? previous : '';
    };

    if (!sessionId) {
      return fetchJSON('/api/history').then(function (data) {
        sel.innerHTML = '';
        sel.appendChild(new Option('最新内容', ''));
        (data.items || []).forEach(function (item) {
          var label = fmtTime(item.updated_at) + '  [' + String(item.format || 'md').toUpperCase() + '] ' +
            (item.title || item.filename);
          sel.appendChild(new Option(label, 'h:' + item.filename));
        });
        keep();
      }).catch(function () { /* 历史列表失败不打断主流程 */ });
    }

    return loadSessionReplies(sessionId, true).then(function (rows) {
      sel.innerHTML = '';
      sel.appendChild(new Option('最新内容', ''));
      var total = rows.length;
      rows.forEach(function (row, index) {
        var number = total - index;
        var text = '#' + number + (index === 0 ? ' (最新)' : '') + ' · ' + (row.title || row.reply_id);
        sel.appendChild(new Option(text, 'r:' + row.reply_id));
      });
      return fetchJSON('/api/history').then(function (data) {
        var items = data.items || [];
        if (!items.length) return;
        var group = document.createElement('optgroup');
        group.label = '历史归档（v3）';
        items.forEach(function (item) {
          var label = fmtTime(item.updated_at) + '  [' + String(item.format || 'md').toUpperCase() + '] ' +
            (item.title || item.filename);
          group.appendChild(new Option(label, 'h:' + item.filename));
        });
        sel.appendChild(group);
      }).catch(function () { /* ignore */ });
    }).then(keep).catch(function () { /* ignore */ });
  }

  function loadHistory(value) {
    if (!value) return refreshLatestNow();
    if (value.indexOf('r:') === 0) {
      var replyId = value.slice(2);
      if (panes.primary.sessionId) return loadReply(panes.primary, panes.primary.sessionId, replyId);
      return Promise.resolve(null);
    }
    if (value.indexOf('h:') === 0) return loadLegacyHistory(value.slice(2));
    return refreshLatestNow();
  }

  /* ---------- 会话焦点 / 分屏 / 元数据 ---------- */

  function renderEmptyPane(pane, message) {
    pane.viewer.content = '';
    pane.viewer.canvasData = null;
    pane.content.innerHTML = '';
    pane.content.hidden = true;
    pane.empty.hidden = false;
    pane.empty.textContent = message;
    pane.docTitle.textContent = '空会话';
    pane.docSub.textContent = '';
  }

  function focusSession(sessionId, opts) {
    opts = opts || {};
    if (!opts.keepMode) {
      app.mode = 'lock';
      updateModeButton();
    }
    var pane = panes.primary;
    pane.sessionId = sessionId;
    pane.boardId = '';
    pane.viewingHistory = false;
    app.pendingBanner = null;
    $('#new-reply-banner').hidden = true;
    var target = null;
    for (var i = 0; i < app.sessions.length; i++) {
      if (app.sessions[i].id === sessionId) { target = app.sessions[i]; break; }
    }
    if (!opts.silent) {
      app.expandedSessions[sessionId] = true;
      if (target) delete app.collapsedGroups[railGroupKey(target)];
      saveRailState();
    }
    renderRail();
    if (!opts.silent) writeUrl({ session: sessionId, reply: opts.reply || null, mode: 'lock', board: null });
    return loadSessionReplies(sessionId, true).then(function (rows) {
      renderRail();
      var replyId = opts.reply || (rows[0] && rows[0].reply_id);
      if (!replyId) {
        pane.replyId = '';
        renderEmptyPane(pane, '这个会话还没有回复。');
        refreshHistory();
        return null;
      }
      return loadReply(pane, sessionId, replyId, { noUrl: !!opts.silent });
    });
  }

  /* ---------- 实时面板（Live Board） ---------- */

  function sortedNumericIds(ids) {
    return ids.sort(function (a, b) {
      return (parseInt(String(a).slice(1), 10) || 0) - (parseInt(String(b).slice(1), 10) || 0);
    });
  }

  /* 原地刷新前的快照：滚动、表格排序/搜索/基准、图表隐藏系列、拓扑缩放、Explorer 激活标签与焦点。 */
  function snapshotPaneView(pane) {
    var snap = {
      scrollTop: pane.content ? pane.content.scrollTop : 0,
      canvasScrollTop: pane.canvasPane ? pane.canvasPane.scrollTop : 0,
      tables: [],
      charts: [],
      graphs: [],
      explorers: []
    };
    sortedNumericIds(Object.keys(pane.viewer.tables || {})).forEach(function (id) {
      var state = pane.viewer.tables[id];
      snap.tables.push({
        sig: (state.columns || []).map(function (c) { return String(c.key); }).join('|'),
        sortKey: state.sortKey || '',
        sortDir: state.sortDir || 'desc',
        query: state.query || '',
        baselineId: state.baselineId || '',
        showDelta: !!state.showDelta,
        hasFilters: !!(state.filters && state.filters.length),
        activeFilters: Array.isArray(state.activeFilters) ? state.activeFilters.slice() : [],
        hasColumnFilters: !!(state.columnFilters && state.columnFilters.length),
        activeColumnFilters: Array.isArray(state.activeColumnFilters) ? state.activeColumnFilters.slice() : [],
        pinBaseline: state.pinBaseline !== false
      });
    });
    sortedNumericIds(Object.keys(pane.viewer.charts || {})).forEach(function (id) {
      var hidden = {};
      var prev = pane.viewer.charts[id].hidden || {};
      Object.keys(prev).forEach(function (key) { hidden[key] = true; });
      snap.charts.push({ hidden: hidden });
    });
    $$('.graph-wrap', pane.canvasRoot).forEach(function (wrap) {
      snap.graphs.push({
        scale: parseFloat(wrap.dataset.scale) || 1,
        mode: wrap.dataset.mode || ''
      });
    });
    var activeEl = document.activeElement;
    $$('.exp-box', pane.canvasRoot).forEach(function (box) {
      var activeBtn = $('.exp-tab[aria-selected="true"]', box);
      var focusedBtn = (activeEl && box.contains(activeEl) && activeEl.classList && activeEl.classList.contains('exp-tab'))
        ? activeEl : null;
      snap.explorers.push({
        sig: box.dataset.expSig || '',
        activeKey: activeBtn ? (activeBtn.dataset.expKey || '') : '',
        activeIdx: activeBtn ? (Number(activeBtn.dataset.expTab) || 0) : 0,
        focusedKey: focusedBtn ? (focusedBtn.dataset.expKey || '') : ''
      });
    });
    return snap;
  }

  function restorePaneView(pane, snap) {
    if (!snap) return;
    var used = {};
    sortedNumericIds(Object.keys(pane.viewer.tables || {})).forEach(function (id, index) {
      var state = pane.viewer.tables[id];
      if (!state) return;
      var sig = (state.columns || []).map(function (c) { return String(c.key); }).join('|');
      var saved = null;
      for (var i = 0; i < snap.tables.length; i++) {
        if (!used[i] && snap.tables[i].sig === sig) { saved = snap.tables[i]; used[i] = true; break; }
      }
      if (!saved && snap.tables[index] && !used[index]) {
        saved = snap.tables[index];
        used[index] = true;
      }
      if (!saved) return;
      state.sortKey = saved.sortKey;
      state.sortDir = saved.sortDir;
      state.query = saved.query;
      state.baselineId = saved.baselineId ? TableCore.resolveBaselineId(state.rows, saved.baselineId) : state.baselineId;
      state.showDelta = (!saved.baselineId && state.baselineId) ? state.showDelta : saved.showDelta;
      var reconciled = TableCore.reconcileFilterState(saved, state);
      state.activeFilters = reconciled.activeFilters;
      state.pinBaseline = reconciled.pinBaseline;
      var colReconciled = TableCore.reconcileColumnFilterState(saved, state);
      state.activeColumnFilters = colReconciled.activeColumnFilters;
      var card = $('.tbl-card[data-tbl-id="' + id + '"]', pane.canvasRoot);
      if (!card) return;
      repaintTableCard(card, state);
    });
    sortedNumericIds(Object.keys(pane.viewer.charts || {})).forEach(function (id, index) {
      var state = pane.viewer.charts[id];
      var saved = snap.charts[index];
      if (!state || !saved) return;
      state.hidden = {};
      Object.keys(saved.hidden || {}).forEach(function (key) { state.hidden[key] = true; });
      var card = $('.chart-card[data-chart-id="' + id + '"]', pane.canvasRoot);
      if (card) paintChart(pane, card);
    });
    $$('.graph-wrap', pane.canvasRoot).forEach(function (wrap, index) {
      var saved = snap.graphs[index];
      if (!saved) return;
      if (saved.mode) wrap.dataset.mode = saved.mode;
      applyGraphScale(wrap, saved.scale);
    });
    var expUsed = {};
    var savedExps = Array.isArray(snap.explorers) ? snap.explorers : [];
    $$('.exp-box', pane.canvasRoot).forEach(function (box, index) {
      var sig = box.dataset.expSig || '';
      var saved = null;
      for (var i = 0; i < savedExps.length; i++) {
        if (!expUsed[i] && savedExps[i].sig && savedExps[i].sig === sig) {
          saved = savedExps[i];
          expUsed[i] = true;
          break;
        }
      }
      if (!saved && savedExps[index] && !expUsed[index]) {
        saved = savedExps[index];
        expUsed[index] = true;
      }
      if (!saved) return;
      var tabs = $$('.exp-tab', box);
      var targetIdx = -1;
      if (saved.activeKey) {
        for (var j = 0; j < tabs.length; j++) {
          if (tabs[j].dataset.expKey === saved.activeKey) { targetIdx = j; break; }
        }
      }
      if (targetIdx < 0 && Number.isInteger(saved.activeIdx) && saved.activeIdx >= 0 && saved.activeIdx < tabs.length) {
        targetIdx = saved.activeIdx;
      }
      if (targetIdx >= 0) {
        activateExplorerTab(box, targetIdx, !!(saved.focusedKey && tabs[targetIdx].dataset.expKey === saved.focusedKey));
      }
    });
    if (pane.content) pane.content.scrollTop = snap.scrollTop;
    if (pane.canvasPane) pane.canvasPane.scrollTop = snap.canvasScrollTop;
  }

  function findBoard(boardId) {
    for (var i = 0; i < app.boards.length; i++) {
      if (app.boards[i].id === boardId) return app.boards[i];
    }
    return null;
  }

  function loadBoard(pane, boardId, opts) {
    opts = opts || {};
    if (!boardId) return Promise.resolve(null);
    pane.loadSeq = (pane.loadSeq || 0) + 1;
    var reqSeq = pane.loadSeq;
    return fetchJSON('/api/boards/' + encodeURIComponent(boardId)).then(function (data) {
      if (isPaneStale(pane, reqSeq)) return null;
      var board = data.board || {};
      var doc = {
        kind: 'board',
        board_id: board.id || boardId,
        project: board.project || '',
        format: board.format || 'md',
        title: board.title || board.label || board.id || boardId,
        content: data.content || '',
        updated_at: board.updated_at || '',
        updated_epoch: Number(board.updated_epoch) || 0,
        ttl_sec: Number(board.ttl_sec) || 0,
        status_hint: board.status_hint || '',
        update_count: Number(board.update_count) || 0,
        seq: Number(board.seq) || 0,
        mtime: Date.now()
      };
      var snapshot = opts.inPlace ? snapshotPaneView(pane) : null;
      renderIntoPane(pane, doc, { keepDrawer: !!opts.inPlace });
      if (snapshot) restorePaneView(pane, snapshot);
      if (pane.name === 'primary') {
        app.pendingBanner = null;
        $('#new-reply-banner').hidden = true;
        $('#back-btn').hidden = true;
        if (!opts.noUrl) writeUrl({ board: doc.board_id, session: null, reply: null, mode: 'lock' });
      } else {
        renderSplitReplies();
      }
      if (!opts.silent) setStatus('online', '已同步 ' + clock());
      renderRail();
      return data;
    }).catch(function (err) {
      if (isPaneStale(pane, reqSeq)) return null;
      if (!opts.inPlace) toast('面板加载失败：' + err.message);
      return null;
    });
  }

  function focusBoard(boardId, opts) {
    opts = opts || {};
    if (!boardId) return Promise.resolve(null);
    if (!opts.keepMode) {
      app.mode = 'lock';
      updateModeButton();
    }
    return loadBoard(panes.primary, boardId, { noUrl: !!opts.silent });
  }

  function toggleBoardPin(board) {
    return postJSON('/api/boards/' + encodeURIComponent(board.id), { pinned: !board.pinned })
      .then(function () { return refreshSessions(); })
      .catch(function (err) { toast('置顶失败：' + err.message); });
  }

  function renameBoard(board) {
    var name = window.prompt('面板显示名', board.label || '');
    if (name === null) return;
    name = String(name).trim();
    if (!name) return;
    postJSON('/api/boards/' + encodeURIComponent(board.id), { label: name })
      .then(function () { return refreshSessions(); })
      .catch(function (err) { toast('重命名失败：' + err.message); });
  }

  /* 本地 5s 时钟：只改 DOM 上的健康标签，绝不轮询服务器。 */
  function boardFromData(el) {
    return {
      updated_epoch: Number(el.getAttribute('data-epoch')) || 0,
      updated_at: el.getAttribute('data-updated') || '',
      ttl_sec: Number(el.getAttribute('data-ttl')) || 0,
      status_hint: el.getAttribute('data-hint') || '',
      update_count: Number(el.getAttribute('data-count')) || 0
    };
  }

  function refreshBoardClocks() {
    var nowMs = Date.now();
    $$('.rail-board').forEach(function (card) {
      var board = boardFromData(card);
      var health = RailTreeCore.computeBoardHealth(board, nowMs);
      var dot = $('.rail-board-dot', card);
      if (dot) {
        dot.dataset.health = health.state;
        dot.title = health.label;
      }
      var pill = $('.rail-board-pill', card);
      if (pill) {
        pill.dataset.health = health.state;
        pill.textContent = health.label;
      }
      var meta = $('.rail-board-meta', card);
      if (meta) {
        meta.textContent = '#' + (board.update_count || 0) + ' · ' +
          RailTreeCore.formatAgeShort(health.ageSec);
      }
    });
    [panes.primary.docSub, panes.secondary.docSub].forEach(function (host) {
      if (!host) return;
      var pill = $('.board-status-pill', host);
      if (!pill) return;
      var board = boardFromData(pill);
      var health = RailTreeCore.computeBoardHealth(board, nowMs);
      pill.dataset.health = health.state;
      pill.textContent = health.label;
      var meta = $('.board-status-meta', host);
      if (meta) {
        var text = '#' + (board.update_count || 0) + ' · ' +
          RailTreeCore.formatAgeShort(health.ageSec);
        if (health.ttlSec > 0) text += ' · TTL ' + health.ttlSec + 's';
        meta.textContent = text;
      }
    });
  }

  function handleBoardEvent(ev) {
    if (!ev || typeof ev !== 'object') return;
    var seq = Number(ev.seq || 0);
    // 与回复事件共用去重游标：SSE 与轮询重复送达时只处理一次
    if (seq && seq <= app.lastHandledSeq) return;
    if (seq) app.lastHandledSeq = seq;
    if (seq > app.globalSeq) app.globalSeq = seq;
    var boardId = ev.board_id || '';
    if (!boardId) return;
    if (panes.primary.boardId === boardId) {
      loadBoard(panes.primary, boardId, { inPlace: true, noUrl: true, silent: true });
    }
    if (splitVisible() && panes.secondary.boardId === boardId) {
      loadBoard(panes.secondary, boardId, { inPlace: true, noUrl: true, silent: true });
    }
    refreshSessions();
  }

  function renderSplitSelect() {
    var sel = $('.sec-session-select');
    if (!sel) return;
    var current = panes.secondary.boardId
      ? 'board:' + panes.secondary.boardId
      : panes.secondary.sessionId;
    sel.innerHTML = '';
    sel.appendChild(new Option('选择分屏会话', ''));
    app.sessions.forEach(function (s) {
      if (s.id === panes.primary.sessionId) return;
      sel.appendChild(new Option(s.label, s.id));
    });
    if (app.boards.length) {
      var optgroup = document.createElement('optgroup');
      optgroup.label = '实时面板';
      app.boards.forEach(function (b) {
        if (b.id === panes.primary.boardId) return;
        optgroup.appendChild(new Option(
          (b.label || b.id) + ' · #' + (Number(b.update_count) || 0),
          'board:' + b.id));
      });
      if (optgroup.children.length) sel.appendChild(optgroup);
    }
    var exists = Array.prototype.some.call(sel.options, function (o) { return o.value === current; });
    sel.value = exists ? current : '';
  }

  function renderSplitReplies() {
    var sel = $('.sec-reply-select');
    if (!sel) return;
    if (panes.secondary.boardId) {
      sel.innerHTML = '<option value="">面板视图</option>';
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    var rows = app.replies[panes.secondary.sessionId] || [];
    var previous = sel.value;
    sel.innerHTML = '';
    sel.appendChild(new Option('最新', ''));
    var total = rows.length;
    rows.forEach(function (row, index) {
      var number = total - index;
      var text = '#' + number + (index === 0 ? ' (最新)' : '') + ' · ' + (row.title || row.reply_id);
      sel.appendChild(new Option(text, row.reply_id));
    });
    var exists = Array.prototype.some.call(sel.options, function (o) { return o.value === previous; });
    sel.value = exists ? previous : '';
  }

  function splitVisible() {
    return !$('#pane-secondary').hidden;
  }

  function openSplit(target, opts) {
    opts = opts || {};
    if (!target) return Promise.resolve(null);
    var isBoard = String(target).indexOf('board:') === 0;
    var boardId = isBoard ? String(target).slice(6) : '';
    if (isBoard) {
      if (!boardId) return Promise.resolve(null);
      if (boardId === panes.primary.boardId) {
        if (!opts.silent) toast('请选择另一个面板来分屏');
        return Promise.resolve(null);
      }
    } else if (target === panes.primary.sessionId) {
      if (!opts.silent) toast('请选择另一个会话来分屏');
      return Promise.resolve(null);
    }
    var pane = panes.secondary;
    $('#pane-secondary').hidden = false;
    if (pane.el) pane.el.hidden = false;
    $('#stage').dataset.split = app.layout || 'h';
    pane.sessionId = isBoard ? '' : target;
    pane.boardId = '';
    pane.loadSeq = (pane.loadSeq || 0) + 1;
    var splitSeq = pane.loadSeq;
    if (!opts.silent) writeUrl({ split: target, layout: app.layout || 'h' });
    renderSplitSelect();
    refitPanes();
    if (isBoard) {
      return loadBoard(pane, boardId, { noUrl: true }).then(function () {
        return null;
      });
    }
    return loadSessionReplies(target, true).then(function (rows) {
      if (isPaneStale(pane, splitSeq) || pane.sessionId !== target) return null;
      renderRail();
      renderSplitReplies();
      if (rows[0]) return loadReply(pane, target, rows[0].reply_id, { noUrl: true });
      renderEmptyPane(pane, '这个会话还没有回复。');
      return null;
    });
  }

  function closeSplit() {
    var pane = panes.secondary;
    pane.loadSeq = (pane.loadSeq || 0) + 1;
    $('#pane-secondary').hidden = true;
    if (pane.el) pane.el.hidden = true;
    $('#stage').dataset.split = '';
    pane.sessionId = '';
    pane.replyId = '';
    pane.boardId = '';
    clearPaneVisualTokens(pane);
    pane.viewer.content = '';
    pane.viewer.canvasData = null;
    pane.viewer.drawer = {};
    pane.viewer.visuals = Object.create(null);
    pane.viewer.visualSeq = 0;
    pane.viewer.visualKeyCounts = Object.create(null);
    pane.viewer.artifactKey = '';
    pane.viewer.artifactSrc = '';
    if (pane.canvasRoot) pane.canvasRoot.innerHTML = '';
    if (pane.artifactFrame) pane.artifactFrame.src = 'about:blank';
    if (pane.viewer.mm && typeof pane.viewer.mm.destroy === 'function') {
      try { pane.viewer.mm.destroy(); } catch (err) { /* ignore */ }
      pane.viewer.mm = null;
    }
    var sel = $('.sec-reply-select');
    if (sel) { sel.disabled = false; sel.innerHTML = '<option value="">最新</option>'; }
    writeUrl({ split: null, layout: null });
    renderRail();
    refitPanes();
  }

  function togglePin(session) {
    return postJSON('/api/sessions/' + encodeURIComponent(session.id), { pinned: !session.pinned })
      .then(function () { return refreshSessions(); })
      .catch(function (err) { toast('置顶失败：' + err.message); });
  }

  function renameSession(session) {
    var name = window.prompt('会话显示名', session.label || '');
    if (name === null) return;
    name = String(name).trim();
    if (!name) return;
    postJSON('/api/sessions/' + encodeURIComponent(session.id), { label: name })
      .then(function () { return refreshSessions(); })
      .catch(function (err) { toast('重命名失败：' + err.message); });
  }

  /* ---------- URL 状态 ---------- */

  function readUrl() {
    var params = new URLSearchParams(window.location.search);
    return {
      board: params.get('board') || '',
      session: params.get('session') || '',
      reply: params.get('reply') || '',
      split: params.get('split') || '',
      layout: params.get('layout') || '',
      mode: params.get('mode') || ''
    };
  }

  function writeUrl(patch) {
    var params = new URLSearchParams(window.location.search);
    Object.keys(patch || {}).forEach(function (key) {
      var value = patch[key];
      if (value === null || value === undefined || value === '') params.delete(key);
      else params.set(key, String(value));
    });
    var query = params.toString();
    window.history.replaceState(null, '', window.location.pathname + (query ? '?' + query : ''));
  }

  function updateModeButton() {
    var btn = $('#mode-btn');
    btn.textContent = app.mode === 'lock' ? '锁定会话' : '跟随全局';
    btn.dataset.mode = app.mode;
  }

  function applyUrl() {
    var url = readUrl();
    if (url.mode === 'lock' || url.mode === 'global') app.mode = url.mode;
    else if (url.session || url.board) app.mode = 'lock';
    app.layout = url.layout === 'v' ? 'v' : 'h';
    updateModeButton();
    var job;
    if (url.board) {
      job = focusBoard(url.board, { silent: true });
    } else if (url.session) {
      job = focusSession(url.session, {
        reply: url.reply,
        silent: true,
        keepMode: url.mode === 'global'
      });
    } else {
      job = loadGlobalLatest(panes.primary);
    }
    return job.then(function () {
      if (url.split) return openSplit(url.split, { silent: true });
      if (splitVisible()) closeSplit();
      return null;
    });
  }

  /* ---------- 实时同步：SSE + 轮询兜底 ---------- */

  function showNewReplyBanner(ev) {
    app.pendingBanner = { session_id: ev.session_id, reply_id: ev.reply_id, title: ev.title };
    $('#new-reply-banner-text').textContent = '本会话有新回复' + (ev.title ? '：' + ev.title : '');
    $('#new-reply-banner').hidden = false;
  }

  function switchToLatestReply() {
    var pending = app.pendingBanner;
    app.pendingBanner = null;
    $('#new-reply-banner').hidden = true;
    var sessionId = (pending && pending.session_id) || panes.primary.sessionId;
    if (!sessionId) return refreshLatestNow();
    closeDrawer();
    panes.primary.viewingHistory = false;
    return loadSessionReplies(sessionId, true).then(function (rows) {
      var replyId = (rows[0] && rows[0].reply_id) || (pending && pending.reply_id);
      if (!replyId) return refreshLatestNow();
      return loadReply(panes.primary, sessionId, replyId);
    });
  }

  function handleEvent(ev) {
    if (!ev || typeof ev !== 'object') return;
    var seq = Number(ev.seq || 0);
    // SSE 与轮询可能同时送达同一条事件：按 seq 去重，避免重复 loadReply / 重复 toast
    if (seq && seq <= app.lastHandledSeq) return;
    if (seq) app.lastHandledSeq = seq;
    if (seq > app.globalSeq) app.globalSeq = seq;
    var sessionId = ev.session_id || '';
    var primary = panes.primary;
    if (!sessionId) {
      refreshLatestNow();
      return;
    }

    /* Level 3 实时刷新：焦点会话与所有展开会话都要立刻看到新的 #N（阅读守卫下也不例外）。 */
    if (sessionId === primary.sessionId || isSessionExpanded(sessionId)) {
      loadSessionReplies(sessionId, true).then(function () { renderRail(); });
    }

    if (sessionId === primary.sessionId) {
      if (drawerOpen() || primary.viewingHistory) {
        // 阅读守卫：不打断抽屉 / 不替换正在回看的历史轮次
        showNewReplyBanner(ev);
        refreshSessions();
        return;
      }
      markSeen(sessionId, seq);
      loadReply(primary, sessionId, ev.reply_id, { noUrl: true }).then(function () {
        writeUrl({ session: sessionId, reply: ev.reply_id, board: null });
      });
      refreshSessions();
      return;
    }

    if (splitVisible() && sessionId === panes.secondary.sessionId) {
      if (!panes.secondary.viewingHistory) {
        loadReply(panes.secondary, sessionId, ev.reply_id, { noUrl: true });
      }
      refreshSessions();
      return;
    }

    if (app.mode === 'global') {
      loadReply(primary, sessionId, ev.reply_id, { noUrl: true }).then(function () {
        writeUrl({ session: sessionId, reply: ev.reply_id, mode: 'global', board: null });
      });
      refreshSessions();
      return;
    }

    // 锁定当前会话：只标记未读 + 非侵入式提示，绝不劫持主窗格
    toastAction('[' + (ev.session_label || sessionId) + ' · ' + (ev.title || '新回复') + ']', '查看', function () {
      focusSession(sessionId, { reply: ev.reply_id });
    });
    refreshSessions();
  }

  function poll() {
    if (app.polling) return Promise.resolve();
    app.polling = true;
    return fetchJSON('/api/state?since=' + app.globalSeq + '&_=' + Date.now()).then(function (data) {
      setStatus('online', '已同步 ' + clock());
      (data.events || []).forEach(function (ev) {
        if (ev && ev.event_type === 'board') handleBoardEvent(ev);
        else handleEvent(ev);
      });
      if (typeof data.seq === 'number' && data.seq > app.globalSeq) app.globalSeq = data.seq;
      return refreshSessions();
    }).catch(function () {
      setStatus('offline', '连接中断，重试中');
    }).then(function () {
      app.polling = false;
    });
  }

  function connectEvents() {
    if (!('EventSource' in window) || app.sse) return;
    try {
      app.sse = new EventSource('/api/events');
    } catch (err) {
      app.sse = null;
      return;
    }
    app.sse.addEventListener('open', function () {
      setStatus('online', '实时已连接');
    });
    app.sse.addEventListener('reply', function (message) {
      var payload = null;
      try { payload = JSON.parse(message.data); } catch (err) { return; }
      handleEvent(payload);
    });
    app.sse.addEventListener('board', function (message) {
      var payload = null;
      try { payload = JSON.parse(message.data); } catch (err) { return; }
      handleBoardEvent(payload);
    });
    app.sse.addEventListener('error', function () {
      setStatus('stale', '实时断线，轮询中');
    });
  }

  /* ---------- 绑定与启动 ---------- */

  function bind() {
    window.addEventListener('message', handleVisualBridgeMessage);
    var moreBtn = $('#more-btn');
    var moreMenu = $('#more-menu');
    var menuBackdrop = $('#menu-backdrop');
    if (moreBtn && moreMenu) {
      moreBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (moreMenu.hidden) openMoreMenu();
        else closeMoreMenu(false);
      });
      if (menuBackdrop) {
        menuBackdrop.addEventListener('click', function () { closeMoreMenu(false); });
      }
      document.addEventListener('click', function (ev) {
        if (moreMenu.hidden) return;
        if (!moreMenu.contains(ev.target) && !moreBtn.contains(ev.target)) closeMoreMenu(false);
      });
      window.addEventListener('blur', function () {
        if (!moreMenu.hidden) closeMoreMenu(false);
      });
    }
    var backdrop = $('#drawer-backdrop');
    if (backdrop) backdrop.addEventListener('click', closeDrawer);
    $('#theme-btn').addEventListener('click', function () {
      setTheme(app.theme === 'dark' ? 'light' : 'dark', true);
    });
    $('#history-select').addEventListener('change', function (ev) {
      closeMoreMenu(true);
      loadHistory(ev.target.value);
    });
    $('#back-btn').addEventListener('click', function () {
      $('#history-select').value = '';
      refreshLatestNow();
    });
    $('#drawer-close').addEventListener('click', closeDrawer);
    $('#rail-toggle').addEventListener('click', toggleRail);
    $('#rail-close').addEventListener('click', closeRail);
    if ($('#rail-reopen')) {
      $('#rail-reopen').addEventListener('click', function () { setRailOpen(true, true); });
    }
    if ($('#rail-backdrop')) {
      $('#rail-backdrop').addEventListener('click', function () { setRailOpen(false, false); });
    }
    var railEl = $('#session-rail');
    if (railEl) {
      railEl.addEventListener('transitionend', function (ev) {
        if (ev.target !== railEl) return;
        if (ev.propertyName !== 'flex-basis' && ev.propertyName !== 'transform') return;
        fitGraphs(panes.primary);
        fitGraphs(panes.secondary);
        fitMindmap(panes.primary);
        fitMindmap(panes.secondary);
      });
    }
    $('#mode-btn').addEventListener('click', function () {
      app.mode = app.mode === 'lock' ? 'global' : 'lock';
      writeUrl({ mode: app.mode });
      updateModeButton();
      toast(app.mode === 'lock' ? '已锁定当前会话：其它会话只提示，不跳转' : '已切换为跟随全局最新回复');
    });
    $('#rail-tabs').addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('button[data-filter]') : null;
      if (!btn) return;
      app.filter = btn.dataset.filter;
      $$('#rail-tabs button').forEach(function (b) { b.dataset.active = String(b === btn); });
      if (app.railView === 'feed') setRailView('sessions');
      else renderRail();
    });
    if ($('#rail-fold-all')) {
      $('#rail-fold-all').addEventListener('click', toggleRailFoldAll);
    }
    $('#feed-btn').addEventListener('click', function () {
      closeMoreMenu(false);
      var nextView = app.railView === 'feed' ? 'sessions' : 'feed';
      if (nextView === 'feed') setRailOpen(true, true);
      setRailView(nextView);
    });
    $('#new-reply-jump').addEventListener('click', switchToLatestReply);
    $('#new-reply-dismiss').addEventListener('click', function () {
      app.pendingBanner = null;
      $('#new-reply-banner').hidden = true;
    });
    $('.sec-close').addEventListener('click', closeSplit);
    $('.sec-session-select').addEventListener('change', function (ev) {
      if (ev.target.value) openSplit(ev.target.value);
    });
    $('.sec-reply-select').addEventListener('change', function (ev) {
      var sessionId = panes.secondary.sessionId;
      if (!sessionId) return;
      var rows = app.replies[sessionId] || [];
      var replyId = ev.target.value || (rows[0] && rows[0].reply_id);
      if (!replyId) return;
      panes.secondary.viewingHistory = false;
      loadReply(panes.secondary, sessionId, replyId, { noUrl: true });
    });
    document.addEventListener('keydown', function (ev) {
      if (RailTreeCore.isRailShortcut(ev)) {
        if (drawerOpen() || moreMenuOpen()) return;
        ev.preventDefault();
        toggleRail();
        return;
      }
      if (ev.key === 'Escape') {
        if (ev.isComposing || ev.keyCode === 229) return;
        if (drawerOpen()) {
          closeDrawer();
          return;
        }
        if (moreMenuOpen()) {
          closeMoreMenu(true);
          return;
        }
        hideAllTableTips();
        var rail = $('#session-rail');
        if (isCompactViewport() && rail && rail.dataset.open !== 'false') {
          setRailOpen(false, false);
          var railToggle = $('#rail-toggle');
          if (railToggle && typeof railToggle.focus === 'function') railToggle.focus();
        }
      }
    });
    if (window.matchMedia) {
      var railMq = window.matchMedia('(max-width: 900px)');
      var onRailViewport = function (ev) {
        var rail = $('#session-rail');
        var open = !rail || rail.dataset.open !== 'false';
        var matches = Boolean(ev && 'matches' in ev ? ev.matches : railMq.matches);
        var tr = RailTreeCore.transitionRailLayout({
          open: open,
          isCompact: !matches,
          savedPref: readSavedRailPref()
        }, matches ? 'viewport-compact' : 'viewport-desktop');
        setRailOpen(tr.open, false);
      };
      if (typeof railMq.addEventListener === 'function') {
        railMq.addEventListener('change', onRailViewport);
      } else if (typeof railMq.addListener === 'function') {
        railMq.addListener(onRailViewport);
      }
    }
    [panes.primary, panes.secondary].forEach(function (pane) {
      pane.el.addEventListener('click', function (ev) {
        var el = ev.target && ev.target.closest ? ev.target.closest('[data-drawer]') : null;
        if (!el) return;
        var payload = pane.viewer.drawer[el.getAttribute('data-drawer')];
        if (payload) openDrawer(payload);
      });
      pane.el.addEventListener('keydown', function (ev) {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        var el = ev.target && ev.target.closest ? ev.target.closest('[data-drawer]') : null;
        if (!el) return;
        ev.preventDefault();
        var payload = pane.viewer.drawer[el.getAttribute('data-drawer')];
        if (payload) openDrawer(payload);
      });
    });
    window.addEventListener('resize', function () {
      hideAllTableTips();
      clearTimeout(bind._t);
      bind._t = setTimeout(function () {
        fitMindmap(panes.primary);
        fitMindmap(panes.secondary);
        fitGraphs(panes.primary);
        fitGraphs(panes.secondary);
      }, 180);
    });
    window.addEventListener('popstate', function () { applyUrl(); });
  }

  var clearBoot = function () {
    document.documentElement.classList.remove('vr-booting');
    delete document.documentElement.dataset.railInit;
  };
  try {
    bind();
    setTheme(app.theme, false);
    updateModeButton();
    var initRail = RailTreeCore.resolveRailLayout({
      savedPref: readSavedRailPref(),
      isCompact: isCompactViewport(),
      compactOpen: false
    });
    setRailOpen(initRail.open, false);
  } finally {
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(clearBoot);
    else setTimeout(clearBoot, 0);
  }
  setMode(panes.primary, 'md');
  setMode(panes.secondary, 'md');
  applySubview(panes.primary);
  applySubview(panes.secondary);
  renderRail();
  refreshSessions().then(function () { return applyUrl(); }).then(function () {
    // 初始状态已通过 refreshSessions()/applyUrl() 对齐，之后的事件才需要逐条处理
    app.lastHandledSeq = app.globalSeq;
    connectEvents();
    poll();
    setInterval(poll, 3000);
    setInterval(refreshBoardClocks, 5000);
  });
})();
</script>
</body>
</html>
"""

HEX_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    clean = hex_color.lstrip("#")
    if len(clean) == 3:
        clean = "".join(ch * 2 for ch in clean)
    r, g, b = int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


class _ArtifactInsertLocator(HTMLParser):
    """用标准库 HTMLParser 精确跳过注释，定位真实 <head> / <html> / <!doctype> 的插入点。"""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=False)
        # HTMLParser.updatepos() counts lines strictly by '\n', not splitlines()
        self._line_offsets = [0]
        parts = text.split("\n")
        for part in parts[:-1]:
            self._line_offsets.append(self._line_offsets[-1] + len(part) + 1)
        self.head_end: int | None = None
        self.html_end: int | None = None
        self.doctype_end: int | None = None

    def _abs_offset(self, line: int, col: int) -> int:
        idx = max(0, min(line - 1, len(self._line_offsets) - 1))
        return self._line_offsets[idx] + col

    def handle_decl(self, decl: str) -> None:
        if self.doctype_end is None and decl.lstrip().lower().startswith("doctype"):
            line, col = self.getpos()
            start = self._abs_offset(line, col)
            self.doctype_end = start + len(decl) + 3  # <! + decl + >

    def handle_starttag(self, tag: str, attrs) -> None:
        low = tag.lower()
        raw = self.get_starttag_text() or ""
        line, col = self.getpos()
        end = self._abs_offset(line, col) + len(raw)
        if low == "head" and self.head_end is None:
            self.head_end = end
        elif low == "html" and self.html_end is None:
            self.html_end = end


def _find_artifact_insert_index(text: str) -> int:
    locator = _ArtifactInsertLocator(text)
    try:
        locator.feed(text)
        locator.close()
    except Exception:
        pass
    for pos in (locator.head_end, locator.html_end, locator.doctype_end):
        if pos is not None and 0 <= pos <= len(text):
            return pos
    return 0


def inject_artifact_tokens(body: bytes, theme: str = "light", accent: str = "") -> bytes:
    """为 HTML Artifact 注入与主工作台同步的 CSS Design Tokens 与实时主题桥接脚本。"""
    mode = "dark" if theme == "dark" else "light"
    safe_accent = accent.strip() if accent and HEX_COLOR_RE.match(accent.strip()) else ("#2dd4bf" if mode == "dark" else "#0f766e")
    light_accent = safe_accent if mode == "light" else "#0f766e"
    dark_accent = safe_accent if mode == "dark" else "#2dd4bf"
    light_soft = _hex_to_rgba(light_accent, 0.10)
    dark_soft = _hex_to_rgba(dark_accent, 0.14)
    snippet = (
        '<style id="vr-design-tokens">'
        ':root{'
        'color-scheme:light;--bg:#ffffff;--bg-soft:#f6f8fa;--bg-elev:#ffffff;'
        '--fg:#1f2328;--fg-muted:#6b7280;--border:#e4e8ec;--border-strong:#d5dbe1;'
        f'--accent:{light_accent};--accent-soft:{light_soft};'
        '--ok:#16a34a;--warn:#d97706;--err:#dc2626;--info:#0284c7;'
        '--radius:12px;--radius-lg:16px;--shadow:0 4px 14px rgba(15,23,42,.10);'
        '}'
        'html[data-theme="dark"]{'
        'color-scheme:dark;--bg:#0d1117;--bg-soft:#161b22;--bg-elev:#161b22;'
        '--fg:#e6edf3;--fg-muted:#8b949e;--border:#21262d;--border-strong:#30363d;'
        f'--accent:{dark_accent};--accent-soft:{dark_soft};'
        '--ok:#3fb950;--warn:#d29922;--err:#f85149;--info:#38bdf8;'
        '--shadow:0 4px 14px rgba(0,0,0,.45);'
        '}'
        '</style>'
        '<script id="vr-theme-bridge">'
        '(function(){'
        f'var d=document.documentElement;d.dataset.theme="{mode}";'
        f'd.style.setProperty("--accent","{safe_accent}");'
        f'd.style.setProperty("--accent-soft","{_hex_to_rgba(safe_accent, 0.14 if mode == "dark" else 0.10)}");'
        'window.addEventListener("message",function(e){'
        'if(window.parent===window||!e||e.source!==window.parent)return;'
        'var m=e.data;if(!m||m.type!=="vr-theme")return;'
        'if(m.theme==="dark"||m.theme==="light")d.dataset.theme=m.theme;'
        'if(typeof m.accent==="string"&&/^#([0-9a-f]{3}|[0-9a-f]{6})$/i.test(m.accent))d.style.setProperty("--accent",m.accent);'
        'if(typeof m.accentSoft==="string"&&/^rgba\\([0-9.,\\s]+\\)$/.test(m.accentSoft))d.style.setProperty("--accent-soft",m.accentSoft);'
        '});})();'
        '</script>'
    )
    text = body.decode("utf-8", errors="replace")
    idx = _find_artifact_insert_index(text)
    return (text[:idx] + snippet + text[idx:]).encode("utf-8")


def iso_time(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


class SSEBroker:
    """极简 stdlib SSE 广播：后台 watcher 兜底，/api/notify 立即唤醒。"""

    def __init__(self, cache_dir: Path, limit: int = SSE_CLIENTS) -> None:
        self.cache_dir = Path(cache_dir)
        self.stop_event = threading.Event()
        self.slots = threading.Semaphore(limit)
        self._clients: set[queue.Queue] = set()
        self._lock = threading.Lock()
        self._sent_seq = 0
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._sent_seq = int(vr_store.read_state(self.cache_dir).get("seq") or 0)
        self._thread = threading.Thread(target=self._watch, name="vr-sse-watch", daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        """state.json 的 seq 变了就推事件，即使写入方没有调用 /api/notify。

        回复事件来自 feed.jsonl，面板事件来自 board_events.jsonl；必须按事件流
        逐条补播 —— 只看 latest_session_id/latest_reply_id 会把面板的 seq 增长
        当成“没有新回复”静默吞掉。
        """
        while not self.stop_event.wait(SSE_POLL):
            try:
                state = vr_store.read_state(self.cache_dir)
            except OSError:
                continue
            seq = int(state.get("seq") or 0)
            if seq <= self._sent_seq:
                continue
            try:
                events = vr_store.state_events(self.cache_dir, since=self._sent_seq, limit=200)
            except OSError:
                events = []
            if not events:
                # seq 涨了但没有可补播的事件（例如仅元数据变更）：先别推进游标，
                # 给写入方一个 SSE_POLL 周期的机会把事件落盘。
                continue
            for event in events:
                self.push(event)

    def push(self, payload: dict) -> None:
        event = dict(payload)
        try:
            seq = int(event.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        with self._lock:
            if seq:
                self._sent_seq = max(self._sent_seq, seq)
            clients = list(self._clients)
        for client in clients:
            try:
                client.put_nowait(event)
            except queue.Full:
                # 慢客户端：丢最旧的一条，保证仍能收到最新状态
                try:
                    client.get_nowait()
                except queue.Empty:
                    pass
                try:
                    client.put_nowait(event)
                except queue.Full:
                    pass

    def register(self) -> queue.Queue | None:
        if not self.slots.acquire(blocking=False):
            return None
        client: queue.Queue = queue.Queue(maxsize=SSE_QUEUE)
        with self._lock:
            self._clients.add(client)
        return client

    def unregister(self, client: queue.Queue) -> None:
        with self._lock:
            if client in self._clients:
                self._clients.discard(client)
                self.slots.release()

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def stop(self) -> None:
        self.stop_event.set()
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.put_nowait(None)
            except queue.Full:
                pass


class Handler(BaseHTTPRequestHandler):
    server_version = "VisualReply/5.0"
    protocol_version = "HTTP/1.1"

    cache_dir: Path = DEFAULT_CACHE_DIR

    # ---------- 输出工具 ----------

    @property
    def broker(self) -> SSEBroker:
        return self.server.broker

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_artifact(self, body: bytes, query: dict) -> None:
        if (query.get("themed") or [""])[0] == "1":
            theme = (query.get("theme") or ["light"])[0]
            accent = (query.get("accent") or [""])[0]
            body = inject_artifact_tokens(body, theme=theme, accent=accent)
        self._send(200, body, "text/html; charset=utf-8")

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=None).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"ok": False, "error": message, "status": status}, status)

    def _read_body(self) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > 4 * 1024 * 1024:
            return None
        if length == 0:
            return b""
        try:
            return self.rfile.read(length)
        except OSError:
            return None

    # ---------- 数据读取 ----------

    def _read_meta(self) -> dict:
        path = self.cache_dir / "meta.json"
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _detect_format(self, meta: dict | None = None) -> str:
        meta = meta if meta is not None else self._read_meta()
        fmt = meta.get("format")
        if fmt in FORMAT_EXT:
            return fmt
        for candidate in ("md", "json", "html"):
            if (self.cache_dir / f"latest{FORMAT_EXT[candidate]}").is_file():
                return candidate
        return "md"

    def _payload_path(self, fmt: str, meta: dict) -> Path:
        name = meta.get("payload_file") if meta.get("format") == fmt else None
        if not isinstance(name, str) or not name:
            name = f"latest{FORMAT_EXT[fmt]}"
        return self.cache_dir / Path(name).name

    @staticmethod
    def _first_heading(text: str) -> str:
        for line in text.splitlines()[:40]:
            line = line.strip()
            if line.startswith("# "):
                return line[2:].strip()
        return ""

    def _title_for(self, fmt: str, content: str, fallback: str = "") -> str:
        title = ""
        if fmt == "md":
            title = self._first_heading(content)
        elif fmt == "json":
            try:
                data = json.loads(content)
            except ValueError:
                data = None
            if isinstance(data, dict):
                for key in ("title", "headline"):
                    value = data.get(key)
                    if isinstance(value, str) and value.strip():
                        title = value.strip()
                        break
        elif fmt == "html":
            match = re.search(r"<title[^>]*>(.*?)</title>", content, re.I | re.S)
            if match:
                title = re.sub(r"\s+", " ", match.group(1)).strip()
        return title or fallback

    def _latest(self) -> dict:
        meta = self._read_meta()
        fmt = self._detect_format(meta)
        payload = self._payload_path(fmt, meta)

        if not payload.is_file():
            for candidate in ("md", "json", "html"):
                alt = self.cache_dir / f"latest{FORMAT_EXT[candidate]}"
                if alt.is_file():
                    fmt, payload = candidate, alt
                    break
            else:
                return {
                    "version": VERSION,
                    "format": fmt,
                    "title": meta.get("title", ""),
                    "content": "",
                    "mtime": 0,
                    "updated_at": None,
                }
        try:
            content = payload.read_text(encoding="utf-8", errors="replace")
            mtime = payload.stat().st_mtime
        except OSError:
            return {"version": VERSION, "format": fmt, "title": "",
                    "content": "", "mtime": 0, "updated_at": None}

        return {
            "version": VERSION,
            "format": fmt,
            "title": meta.get("title") or self._title_for(fmt, content) or "未命名回复",
            "content": content,
            "mtime": mtime,
            "updated_at": iso_time(mtime),
            "seq": int(meta.get("seq") or 0),
            "session_id": meta.get("session_id") or "",
            "reply_id": meta.get("reply_id") or "",
        }

    def _history_files(self) -> list[Path]:
        files = vr_store.legacy_history_files(self.cache_dir)
        return files[:HISTORY_LIMIT]

    def _legacy_only_history_files(self) -> list[Path]:
        """真正的 v3 遗留归档：sidecar 里没有 reply_id 的历史文件。"""
        files = []
        for path in vr_store.legacy_history_files(self.cache_dir):
            sidecar = self._sidecar_meta(path)
            if not sidecar.get("reply_id"):
                files.append(path)
        return files

    def _sidecar_meta(self, path: Path) -> dict:
        candidates = [path.with_name(path.name + ".meta.json")]
        if path.suffix == ".md":
            candidates.append(path.with_suffix(".json"))
        for sidecar in candidates:
            if not sidecar.is_file():
                continue
            try:
                data = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data
        return {}

    def _history_item(self, path: Path) -> dict:
        fmt = EXT_FORMAT.get(path.suffix.lower(), "md")
        sidecar = self._sidecar_meta(path)

        title = sidecar.get("title") if isinstance(sidecar.get("title"), str) else ""
        if not title:
            try:
                head = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                head = ""
            title = self._title_for(fmt, head)

        try:
            st = path.stat()
        except OSError:
            st = None

        updated_at = sidecar.get("updated_at")
        if not isinstance(updated_at, str) or not updated_at:
            updated_at = iso_time(st.st_mtime) if st else None

        return {
            "filename": path.name,
            "format": fmt,
            "title": title or path.stem,
            "mtime": st.st_mtime if st else 0,
            "updated_at": updated_at,
            "size": st.st_size if st else 0,
            "seq": int(sidecar.get("seq") or 0),
            "session_id": sidecar.get("session_id") or "",
            "reply_id": sidecar.get("reply_id") or "",
        }

    @staticmethod
    def _safe_name(name: str) -> bool:
        if not name or name.startswith(".") or ".." in name:
            return False
        if "/" in name or "\\" in name or "\x00" in name:
            return False
        return name.endswith((".md", ".json", ".html"))

    def _history_path(self, name: str) -> Path | None:
        if not self._safe_name(name):
            return None
        hist = self.cache_dir / "history"
        target = hist / name
        try:
            if target.resolve().parent != hist.resolve():
                return None
        except OSError:
            return None
        return target if target.is_file() else None

    def _artifact_payload(self, name: str | None) -> Path | None:
        if name is None:
            meta = self._read_meta()
            fmt = self._detect_format(meta)
            if fmt != "html":
                return None
            payload = self._payload_path(fmt, meta)
            return payload if payload.is_file() else None
        target = self._history_path(name)
        if target is None or target.suffix.lower() != ".html":
            return None
        return target

    # ---------- 会话接口 ----------

    def _sessions_payload(self) -> dict:
        state = vr_store.read_state(self.cache_dir)
        sessions = vr_store.list_sessions(self.cache_dir)
        boards = vr_store.list_boards(self.cache_dir)
        legacy = len(self._legacy_only_history_files())
        return {
            "version": VERSION,
            "seq": state["seq"],
            "latest_session_id": state["latest_session_id"],
            "latest_reply_id": state["latest_reply_id"],
            "sessions": sessions,
            "boards": boards,
            "count": len(sessions),
            "board_count": len(boards),
            "legacy_count": legacy,
        }

    def _feed_payload(self, limit: int) -> dict:
        items = vr_store.feed_items(self.cache_dir, limit)
        legacy_items: list[dict] = []
        remaining = max(0, limit - len(items))
        if remaining:
            for path in self._legacy_only_history_files()[:remaining]:
                item = self._history_item(path)
                legacy_items.append({
                    "seq": int(item.get("seq") or 0),
                    "session_id": item.get("session_id") or "",
                    "session_label": "历史归档",
                    "client": "",
                    "project": "",
                    "reply_id": item.get("reply_id") or "",
                    "filename": item.get("filename"),
                    "format": item.get("format"),
                    "title": item.get("title"),
                    "chars": item.get("size") or 0,
                    "updated_at": item.get("updated_at"),
                    "legacy": True,
                })
        merged = items + legacy_items
        return {
            "version": VERSION,
            "items": merged,
            "count": len(merged),
            "legacy_count": len(legacy_items),
        }

    def _state_payload(self, since: int) -> dict:
        state = vr_store.read_state(self.cache_dir)
        events = vr_store.state_events(self.cache_dir, since, limit=200)
        return {
            "version": VERSION,
            "seq": state["seq"],
            "events": events,
            "latest_session_id": state["latest_session_id"],
            "latest_reply_id": state["latest_reply_id"],
        }

    # ---------- SSE ----------

    def _sse(self) -> None:
        broker = self.broker
        client = broker.register()
        if client is None:
            self._error(503, "SSE 客户端已达上限")
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(b": connected\n\n")
            self.wfile.write(b"retry: 1500\n\n")
            self.wfile.flush()
            while not broker.stop_event.is_set():
                try:
                    event = client.get(timeout=SSE_KEEPALIVE)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if event is None:
                    break
                event_name = "board" if event.get("event_type") == "board" else "reply"
                frame = (
                    "id: " + str(int(event.get("seq") or 0)) + "\n"
                    "event: " + event_name + "\n"
                    "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
                ).encode("utf-8")
                self.wfile.write(frame)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            broker.unregister(client)

    # ---------- 路由 ----------

    def _segments(self, path: str) -> list[str]:
        return [unquote(part) for part in path.split("/") if part]

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        query = parse_qs(parsed.query)

        if path == "/":
            self._send(200, PAGE_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if path == "/healthz":
            broker = self.server.broker
            self._json({"ok": True, "service": SERVICE_NAME, "version": VERSION,
                        "pid": os.getpid(),
                        "port": self.server.server_address[1],
                        "cache_dir": str(self.cache_dir),
                        "seq": vr_store.read_state(self.cache_dir)["seq"],
                        "sse_clients": broker.client_count() if broker else 0})
            return
        if path == "/api/latest":
            self._json(self._latest())
            return
        if path == "/api/history":
            items = [self._history_item(p) for p in self._history_files()]
            self._json({"version": VERSION, "items": items, "count": len(items)})
            return
        if path == "/api/sessions":
            self._json(self._sessions_payload())
            return
        if path == "/api/boards":
            boards = vr_store.list_boards(self.cache_dir)
            state = vr_store.read_state(self.cache_dir)
            self._json({"version": VERSION, "seq": state["seq"],
                        "boards": boards, "count": len(boards)})
            return
        if path == "/api/feed":
            try:
                limit = int((query.get("limit") or [str(FEED_LIMIT)])[0])
            except (TypeError, ValueError):
                limit = FEED_LIMIT
            limit = max(1, min(limit, 500))
            self._json(self._feed_payload(limit))
            return
        if path == "/api/state":
            try:
                since = int((query.get("since") or ["0"])[0])
            except (TypeError, ValueError):
                self._error(400, "since 必须是整数")
                return
            self._json(self._state_payload(max(0, since)))
            return
        if path == "/api/events":
            self._sse()
            return
        if path.startswith("/api/history/"):
            raw = unquote(path[len("/api/history/"):])
            if not self._safe_name(raw):
                self._error(400, "非法的文件名")
                return
            target = self._history_path(raw)
            if target is None:
                self._error(404, "历史记录不存在")
                return
            item = self._history_item(target)
            try:
                item["content"] = target.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                self._error(500, f"读取失败: {exc}")
                return
            self._json(item)
            return
        if path.startswith("/artifact/session/"):
            parts = self._segments(path)
            if len(parts) != 4 or parts[0] != "artifact" or parts[1] != "session":
                self._error(404, "HTML Artifact 不存在")
                return
            session_id, reply_id = parts[2], parts[3]
            if not vr_store.is_safe_id(session_id) or not vr_store.is_safe_id(reply_id):
                self._error(400, "非法的会话或回复 ID")
                return
            meta = vr_store.read_reply_meta(self.cache_dir, session_id, reply_id)
            target = vr_store.reply_file(self.cache_dir, session_id, reply_id)
            if meta is None or target is None or target.suffix.lower() != ".html":
                self._error(404, "HTML Artifact 不存在")
                return
            try:
                body = target.read_bytes()
            except OSError as exc:
                self._error(500, f"读取失败: {exc}")
                return
            self._send_artifact(body, query)
            return
        if path.startswith("/api/sessions/"):
            parts = self._segments(path)
            if len(parts) < 3 or parts[0] != "api" or parts[1] != "sessions":
                self._error(404, "未找到该路径")
                return
            session_id = parts[2]
            if not vr_store.is_safe_id(session_id):
                self._error(400, "非法的会话 ID")
                return
            session = vr_store.read_session(self.cache_dir, session_id)
            if session is None:
                self._error(404, "会话不存在")
                return
            if len(parts) == 4 and parts[3] == "replies":
                try:
                    limit = int((query.get("limit") or [str(REPLY_LIMIT)])[0])
                except (TypeError, ValueError):
                    limit = REPLY_LIMIT
                limit = max(1, min(limit, 1000))
                replies = vr_store.list_replies(self.cache_dir, session_id, limit)
                self._json({"version": VERSION, "session": session,
                            "replies": replies, "count": len(replies)})
                return
            if len(parts) == 5 and parts[3] == "replies":
                reply_id = parts[4]
                if not vr_store.is_safe_id(reply_id):
                    self._error(400, "非法的回复 ID")
                    return
                data = vr_store.read_reply(self.cache_dir, session_id, reply_id)
                if data is None:
                    self._error(404, "回复不存在")
                    return
                self._json({"version": VERSION, "session": session,
                            "reply": data["reply"], "content": data["content"]})
                return
            self._error(404, "未找到该路径")
            return
        if path.startswith("/api/boards/"):
            parts = self._segments(path)
            if len(parts) != 3 or parts[0] != "api" or parts[1] != "boards":
                self._error(404, "未找到该路径")
                return
            board_id = parts[2]
            if not vr_store.is_safe_id(board_id):
                self._error(400, "非法的面板 ID")
                return
            data = vr_store.read_board(self.cache_dir, board_id)
            if data is None:
                self._error(404, "面板不存在")
                return
            self._json({"version": VERSION, "board": data["board"],
                        "content": data["content"]})
            return
        if path.startswith("/artifact/board/"):
            parts = self._segments(path)
            if len(parts) != 3 or parts[0] != "artifact" or parts[1] != "board":
                self._error(404, "HTML Artifact 不存在")
                return
            board_id = parts[2]
            if not vr_store.is_safe_id(board_id):
                self._error(400, "非法的面板 ID")
                return
            data = vr_store.read_board(self.cache_dir, board_id)
            if data is None or str(data["board"].get("format") or "") != "html":
                self._error(404, "HTML Artifact 不存在")
                return
            self._send_artifact(data["content"].encode("utf-8"), query)
            return
        if path == "/artifact/latest":
            target = self._artifact_payload(None)
            if target is None:
                self._error(404, "当前不是 HTML Artifact")
                return
            try:
                body = target.read_bytes()
            except OSError as exc:
                self._error(500, f"读取失败: {exc}")
                return
            self._send_artifact(body, query)
            return
        if path.startswith("/artifact/history/"):
            raw = unquote(path[len("/artifact/history/"):])
            target = self._artifact_payload(raw)
            if target is None:
                self._error(404, "HTML Artifact 不存在")
                return
            try:
                body = target.read_bytes()
            except OSError as exc:
                self._error(500, f"读取失败: {exc}")
                return
            self._send_artifact(body, query)
            return

        self._error(404, "未找到该路径")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")

        body = self._read_body()
        if body is None:
            self._error(400, "请求体缺失或过大")
            return
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self._error(400, "JSON 解析失败")
            return
        if not isinstance(payload, dict):
            self._error(400, "请求体必须是 JSON 对象")
            return

        if path == "/api/notify":
            self.broker.push(payload)
            self._json({"ok": True, "version": VERSION})
            return

        parts = self._segments(path)
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "sessions":
            session_id = parts[2]
            if not vr_store.is_safe_id(session_id):
                self._error(400, "非法的会话 ID")
                return
            label = payload.get("label")
            pinned = payload.get("pinned")
            if label is not None and not isinstance(label, str):
                self._error(400, "label 必须是字符串")
                return
            if pinned is not None and not isinstance(pinned, bool):
                self._error(400, "pinned 必须是布尔值")
                return
            if label is None and pinned is None:
                self._error(400, "没有可更新的字段（label / pinned）")
                return
            try:
                with vr_store.cache_lock(self.cache_dir):
                    record = vr_store.update_session(self.cache_dir, session_id,
                                                     label=label, pinned=pinned)
            except vr_store.LockTimeout:
                self._error(503, "缓存目录正忙，请稍后重试")
                return
            except OSError as exc:
                self._error(500, f"写入失败: {exc}")
                return
            if record is None:
                self._error(404, "会话不存在")
                return
            self._json({"ok": True, "version": VERSION, "session": record})
            return
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "boards":
            board_id = parts[2]
            if not vr_store.is_safe_id(board_id):
                self._error(400, "非法的面板 ID")
                return
            label = payload.get("label")
            pinned = payload.get("pinned")
            if label is not None and not isinstance(label, str):
                self._error(400, "label 必须是字符串")
                return
            if pinned is not None and not isinstance(pinned, bool):
                self._error(400, "pinned 必须是布尔值")
                return
            if label is None and pinned is None:
                self._error(400, "没有可更新的字段（label / pinned）")
                return
            try:
                with vr_store.cache_lock(self.cache_dir):
                    record = vr_store.update_board(self.cache_dir, board_id,
                                                   label=label, pinned=pinned)
            except vr_store.LockTimeout:
                self._error(503, "缓存目录正忙，请稍后重试")
                return
            except OSError as exc:
                self._error(500, f"写入失败: {exc}")
                return
            if record is None:
                self._error(404, "面板不存在")
                return
            self._json({"ok": True, "version": VERSION, "board": record})
            return

        self._error(404, "未找到该路径")

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def log_request(self, code="-", size="-") -> None:
        pass


class VisualReplyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    #: 多 Agent 会同时发布 / 轮询，默认 backlog=5 会丢 SYN（客户端要等 1s 重传）
    request_queue_size = 128
    broker: SSEBroker | None = None


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="visual-reply 本地预览服务（多会话工作台）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"监听端口（默认 {DEFAULT_PORT}）")
    parser.add_argument("--cache-dir", default=str(DEFAULT_CACHE_DIR),
                        help=f"缓存目录（默认 {DEFAULT_CACHE_DIR}）")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    cache_dir = Path(args.cache_dir).expanduser().resolve()
    (cache_dir / "history").mkdir(parents=True, exist_ok=True)
    (cache_dir / "sessions").mkdir(parents=True, exist_ok=True)

    broker = SSEBroker(cache_dir)
    handler = type("BoundHandler", (Handler,), {"cache_dir": cache_dir})
    httpd = VisualReplyServer((args.host, args.port), handler)
    httpd.broker = broker
    port = httpd.server_address[1]

    pid_file = cache_dir / f".server-{port}.json"
    pid_file.write_text(json.dumps({
        "service": SERVICE_NAME,
        "version": VERSION,
        "pid": os.getpid(),
        "port": port,
        "cache_dir": str(cache_dir),
        "started_at": iso_time(time.time()),
    }, ensure_ascii=False), encoding="utf-8")

    def cleanup() -> None:
        try:
            if pid_file.exists():
                data = json.loads(pid_file.read_text(encoding="utf-8"))
                if data.get("pid") == os.getpid():
                    pid_file.unlink()
        except (OSError, ValueError):
            pass

    def stop(_signum, _frame) -> None:
        # 先放 SSE 处理器退出，再关闭 serve_forever；daemon 线程保证毫秒级退出
        broker.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    broker.start()
    print(f"{SERVICE_NAME} v{VERSION} listening on http://{args.host}:{port} (cache={cache_dir})",
          file=sys.stderr, flush=True)
    try:
        httpd.serve_forever(poll_interval=0.2)
    finally:
        broker.stop()
        httpd.server_close()
        cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
