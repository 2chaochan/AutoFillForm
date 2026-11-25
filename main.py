"""兼容旧启动方式；推荐使用 fill-agent 或 python -m fill_agent。"""

from fill_agent.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
