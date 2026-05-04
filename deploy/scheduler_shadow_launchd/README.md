# YOGA Scheduler Shadow Background Runner

This runner starts `yoga_scheduler_queue.py --shadow-daemon --dry-run`.
It does not replace `yoga_scheduler.py` and does not execute real tasks.

## Current Safe Command

Use this from a normal Terminal session:

```bash
cd /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
deploy/scheduler_shadow_launchd/start_scheduler_shadow_nohup.sh
```

Status:

```bash
deploy/scheduler_shadow_launchd/status_scheduler_shadow_nohup.sh
```

Stop:

```bash
deploy/scheduler_shadow_launchd/stop_scheduler_shadow_nohup.sh
```

Outputs:

```text
track/scheduler_shadow.db
logs/scheduler_shadow_YYYYMMDD.jsonl
logs/scheduler_shadow_nohup.log
logs/scheduler_shadow_nohup.err.log
```

## LaunchAgent Option

The LaunchAgent files are included but may be blocked by macOS privacy/TCC when
the project is under `~/Documents`. The symptom is:

```text
/bin/bash: .../run_scheduler_shadow.sh: Operation not permitted
```

If you want LaunchAgent persistence, grant Full Disk Access to Terminal and the
launchd-managed shell context, then install:

```bash
deploy/scheduler_shadow_launchd/install_scheduler_shadow_launchagent.sh
```

Status:

```bash
deploy/scheduler_shadow_launchd/status_scheduler_shadow_launchagent.sh
```

Uninstall:

```bash
deploy/scheduler_shadow_launchd/uninstall_scheduler_shadow_launchagent.sh
```

If LaunchAgent exits with code 126, uninstall it and use the `nohup` runner.
