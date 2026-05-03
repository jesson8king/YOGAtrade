#!/usr/bin/env python3
"""
yoga_heartbeat.py — V18.0 Mac 心跳端点

功能:
  1. 在 Mac 本地启动轻量 HTTP 服务(端口 5099)
  2. VPS yoga_failsafe.py 通过 Tailscale 访问此端点确认 Mac 在线
  3. 返回 scheduler/sentinel/sentry 进程状态 + 数据新鲜度

端点:
  GET /yoga/heartbeat → {"alive": true, "scheduler": true, ...}
  GET /health → {"status": "ok"}
"""

import os
import sys
import json
import time
import subprocess
import threading
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_PATH)

PORT = 5099


def check_process(name_pattern):
    """检查指定名称模式的 Python 进程是否存在"""
    try:
        result = subprocess.run(
            ['pgrep', '-f', name_pattern],
            capture_output=True, text=True, timeout=5
        )
        return result.returncode == 0
    except Exception:
        return False


def get_data_freshness():
    """检查关键数据文件的新鲜度"""
    freshness = {}
    files_to_check = {
        'yoga_state': os.path.join(BASE_PATH, 'track', 'yoga_state.json'),
        'regime': os.path.join(BASE_PATH, 'regime_today.json'),
        'scheduler_log': os.path.join(BASE_PATH, 'logs', 'scheduler_mac.log'),
    }
    now = time.time()
    for key, path in files_to_check.items():
        if os.path.exists(path):
            mtime = os.path.getmtime(path)
            age_min = round((now - mtime) / 60, 1)
            freshness[key] = {'age_min': age_min, 'ok': age_min < 60}
        else:
            freshness[key] = {'age_min': -1, 'ok': False}
    return freshness


class HeartbeatHandler(BaseHTTPRequestHandler):
    """心跳 HTTP 请求处理器"""

    def do_GET(self):
        if self.path == '/yoga/heartbeat':
            status = {
                'alive': True,
                'timestamp': datetime.now().isoformat(),
                'scheduler': check_process('yoga_scheduler.py'),
                'sentinel': check_process('jaeger_sentinel.py'),
                'sentry': check_process('jaeger_live_sentry.py'),
                'data_freshness': get_data_freshness(),
            }
            self._respond(200, status)

        elif self.path == '/health':
            self._respond(200, {'status': 'ok', 'time': datetime.now().isoformat()})

        else:
            self._respond(404, {'error': 'not found'})

    def do_POST(self):
        """V20.1: 支持 POST 请求"""
        if self.path == '/api/hermes/ask':
            self._handle_hermes_ask()
        else:
            self._respond(404, {'error': 'not found'})

    def _handle_hermes_ask(self):
        """Hermes 深度分析 — Telegram 通过此端点调用 Tool Use"""
        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length).decode('utf-8') if content_length else '{}'
            data = json.loads(body)
        except Exception:
            self._respond(400, {'ok': False, 'error': 'invalid json'})
            return

        question = data.get('question', '').strip()
        if not question:
            self._respond(400, {'ok': False, 'error': 'question is required'})
            return
        if len(question) > 500:
            self._respond(400, {'ok': False, 'error': 'question too long (max 500)'})
            return

        cmd = [sys.executable, os.path.join(BASE_PATH, 'yoga_hermes.py'),
               'ask', '--deep', question]

        t0 = time.time()
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=120, cwd=BASE_PATH,
                env={**os.environ, 'YOGA_BASE_PATH': BASE_PATH}
            )
            elapsed = round(time.time() - t0, 1)

            # 提取 AI 回答（在 ─── 分隔线之间）
            output = result.stdout
            lines = output.split('\n')
            in_answer = False
            answer_lines = []
            for line in lines:
                if '🧠 Hermes 深度分析:' in line:
                    in_answer = True
                    continue
                if in_answer:
                    if line.strip().startswith('─' * 10):
                        if answer_lines:
                            break
                        continue
                    answer_lines.append(line)

            answer = '\n'.join(answer_lines).strip()
            if not answer:
                answer = output[-2000:].strip() if output else '分析失败'

            self._respond(200, {
                'ok': True,
                'answer': answer,
                'elapsed_sec': elapsed,
            })

        except subprocess.TimeoutExpired:
            self._respond(504, {
                'ok': False, 'error': 'timeout',
                'detail': '深度分析超时(>120s)',
            })
        except Exception as e:
            self._respond(500, {'ok': False, 'error': str(e)})

    def _respond(self, code, data):
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def log_message(self, format, *args):
        """抑制默认日志输出，避免刷屏"""
        pass


def main():
    server = HTTPServer(('0.0.0.0', PORT), HeartbeatHandler)
    print(f"🫀 YOGA Heartbeat v20.1 启动: http://0.0.0.0:{PORT}")
    print(f"   ├─ GET  /yoga/heartbeat  — 心跳状态")
    print(f"   ├─ GET  /health          — 健康检查")
    print(f"   └─ POST /api/hermes/ask  — Hermes 深度分析 [V20.1]")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()
        print("心跳服务已停止")


if __name__ == '__main__':
    main()
