#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
兼容入口：旧的 yoga_opus_brain.py 已迁移到 final_review_brain.py。
保留本文件仅用于兼容旧调度、旧命令和旧导入路径。
"""

from final_review_brain import (  # noqa: F401
    call_final_review,
    call_opus,
    check_review_connectivity,
    check_status,
    gather_context,
    prepare_context,
    generate_final_review_decision,
    generate_opus_decision,
)


if __name__ == '__main__':
    import sys

    cmds = {
        'generate': generate_final_review_decision,
        'prepare': prepare_context,
        'status': check_status,
    }
    if len(sys.argv) > 1 and sys.argv[1] in cmds:
        cmds[sys.argv[1]]()
    else:
        print("用法:")
        print("  python3 final_review_brain.py generate  # 自动生成晚场终审决策")
        print("  python3 final_review_brain.py prepare   # 仅准备数据摘要")
        print("  python3 final_review_brain.py status    # 检查终审状态")
