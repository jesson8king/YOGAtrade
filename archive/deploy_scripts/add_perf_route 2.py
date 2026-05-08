#!/usr/bin/env python3
"""Add performance route to yoga_engine_intel.py"""
import py_compile

fp = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/yoga_engine_intel.py"
with open(fp) as f:
    c = f.read()

old = "        'kpl-collector-stop': run_kpl_collector_stop,"
new = "        'kpl-collector-stop': run_kpl_collector_stop,\n        'performance': lambda: __import__('yoga_performance').run_performance_tracking(),  # V17.3-P0"

if 'performance' not in c and old in c:
    c = c.replace(old, new)
    with open(fp, 'w') as f:
        f.write(c)
    print('✅ performance route added')
elif 'performance' in c:
    print('ℹ️ already exists')
else:
    print('⚠️ marker not found')

py_compile.compile(fp, doraise=True)
print('✅ syntax OK')
