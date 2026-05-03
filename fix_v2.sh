#!/usr/bin/env bash
set -euo pipefail
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base

echo "===== Fix A: 给 jaeger_dragon_return.py 添加 LEADER_SQS_MIN 常量 ====="

# 找到 _get_limit_leaders 函数定义行号
LINE=$(grep -n 'def _get_limit_leaders' jaeger_dragon_return.py | head -1 | cut -d: -f1)
if [ -z "$LINE" ]; then
    echo "❌ 找不到 _get_limit_leaders 函数"
    exit 1
fi

# 检查是否已经有 LEADER_SQS_MIN 定义
if grep -q '^LEADER_SQS_MIN' jaeger_dragon_return.py; then
    echo "  ⏭️ LEADER_SQS_MIN 已存在，跳过"
else
    # 在 _get_limit_leaders 函数前插入常量定义
    # 先找到函数前面的空行或注释块起始位置
    # 我们在函数定义行之前插入
    sed -i "${LINE}i\\
# ── 连板扩散参数 ──\\
LEADER_SQS_MIN   = 70    # 龙头最低SQS评分\\
FOLLOWER_PCT_MAX = 15.0  # 候选近5日最大涨幅(%)\\
" jaeger_dragon_return.py
    echo "  ✅ 已在第${LINE}行前插入 LEADER_SQS_MIN = 70"
fi

# 检查 FOLLOWER_PCT_MAX 是否也需要（可能已定义）
if grep -q 'FOLLOWER_PCT_MAX' jaeger_dragon_return.py | grep -v '^#' | grep -v 'FOLLOWER_PCT_MAX\s*=' > /dev/null 2>&1; then
    echo "  ℹ️ FOLLOWER_PCT_MAX 引用存在"
fi

python3 -c "import py_compile; py_compile.compile('jaeger_dragon_return.py', doraise=True)" && echo "  ✅ dragon_return 语法OK" || echo "  ❌ dragon_return 语法错误"

echo ""
echo "===== Fix B: 修复 yoga_position_analyst.py 的 build_ai_prompt 引用 ====="

# 当前第66行: build_ai_prompt    = _spec["build_ai_prompt"]
# 需要改成: build_ai_prompt    = build_prompt_with_scene
# 因为 build_prompt_with_scene 在本文件第215行定义，但第66行在它之前执行
# 所以需要把这行改成一个延迟引用，或者直接删掉这行（因为第253行直接调用 build_ai_prompt(payload)）

# 方案：把第66行替换为一个占位注释，然后在 build_prompt_with_scene 定义之后加一行赋值
# 实际上更简单：build_prompt_with_scene 就是 build_ai_prompt 的实现
# 第253行: base = build_ai_prompt(payload) 
# 所以只需让 build_ai_prompt 指向 build_prompt_with_scene

# 最简方案：把第66行删掉，在 build_prompt_with_scene 定义之后加 build_ai_prompt = build_prompt_with_scene

if grep -q 'build_ai_prompt.*=.*_spec\["build_ai_prompt"\]' yoga_position_analyst.py; then
    # 删除那行
    sed -i '/build_ai_prompt.*=.*_spec\["build_ai_prompt"\]/d' yoga_position_analyst.py
    echo "  ✅ 已删除 _spec[\"build_ai_prompt\"] 引用"
else
    echo "  ⏭️ _spec[\"build_ai_prompt\"] 行已不存在"
fi

# 在 build_prompt_with_scene 函数定义结束后添加别名
# 找到 build_prompt_with_scene 函数的末尾：下一个 def 或文件末尾
# 更简单的方法：在 def build_prompt_with_scene 行之前加别名不行（函数还没定义）
# 在函数定义之后、下一个 def 之前插入

# 检查是否已经有 build_ai_prompt = build_prompt_with_scene
if grep -q 'build_ai_prompt\s*=\s*build_prompt_with_scene' yoga_position_analyst.py; then
    echo "  ⏭️ build_ai_prompt 别名已存在"
else
    # 找 build_prompt_with_scene 定义行
    BPS_LINE=$(grep -n 'def build_prompt_with_scene' yoga_position_analyst.py | head -1 | cut -d: -f1)
    if [ -z "$BPS_LINE" ]; then
        echo "  ❌ 找不到 build_prompt_with_scene 定义"
        exit 1
    fi
    
    # 从该行往下找下一个顶层 def（非缩进的def）
    NEXT_DEF=$(awk -v start="$((BPS_LINE+1))" 'NR > start && /^def / { print NR; exit }' yoga_position_analyst.py)
    
    if [ -n "$NEXT_DEF" ]; then
        # 在下一个def之前插入别名
        INSERT_AT=$((NEXT_DEF))
        sed -i "${INSERT_AT}i\\
# 兼容别名：旧代码引用 build_ai_prompt\\
build_ai_prompt = build_prompt_with_scene\\
" yoga_position_analyst.py
        echo "  ✅ 已在第${INSERT_AT}行插入 build_ai_prompt = build_prompt_with_scene"
    else
        # 没有下一个def，追加到文件末尾
        echo "" >> yoga_position_analyst.py
        echo "# 兼容别名：旧代码引用 build_ai_prompt" >> yoga_position_analyst.py
        echo "build_ai_prompt = build_prompt_with_scene" >> yoga_position_analyst.py
        echo "  ✅ 已在文件末尾追加 build_ai_prompt = build_prompt_with_scene"
    fi
fi

python3 -c "import py_compile; py_compile.compile('yoga_position_analyst.py', doraise=True)" && echo "  ✅ position_analyst 语法OK" || echo "  ❌ position_analyst 语法错误"

echo ""
echo "===== 验证 ====="
echo ""
echo "--- 验证 dragon_return (limit_propagation) ---"
python3 -c "
import sys, os
sys.path.insert(0, '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
os.chdir('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
from jaeger_dragon_return import scan_phase_a
print('  ✅ scan_phase_a 可正常 import')
" 2>&1 | tail -5

echo ""
echo "--- 验证 position_analyst ---"
python3 -c "
import sys, os
sys.path.insert(0, '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
os.chdir('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
exec(open('yoga_position_analyst.py').read().split('if __name__')[0])
print('  ✅ position_analyst 模块级代码正常')
" 2>&1 | tail -5

echo ""
echo "===== DONE ====="
