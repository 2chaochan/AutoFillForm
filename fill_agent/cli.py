"""命令行入口。"""

import argparse
import json
from pathlib import Path

from dotenv import load_dotenv

from .config import SYSTEM_PROMPT, Settings


def main(argv=None):
    parser = argparse.ArgumentParser(description="Excel 数据整理与填报 Agent")
    parser.add_argument("--env-file", default=".env", help="配置文件路径（默认当前目录 .env）")
    parser.add_argument("--version", action="version", version="%(prog)s 0.1.0")
    parser.add_argument("--outputs", type=Path, help="首次任务的 CSV 或 XLSX 验收约束 JSON 文件")
    args = parser.parse_args(argv)
    load_dotenv(args.env_file, override=False)
    try:
        from .verification import Delivery

        outputs = None
        if args.outputs:
            outputs = json.loads(args.outputs.read_text(encoding="utf-8-sig"))
            if not outputs:
                raise ValueError("输出约束不能为空")
            Delivery(outputs)
        settings = Settings.from_env()
        settings.validate()
        Path(settings.db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        from .agent import FillAgent

        agent = FillAgent(
            api_key=settings.api_key,
            base_url=settings.base_url,
            model=settings.model,
            db_path=settings.db_path,
            max_iterations=settings.max_iterations,
            system_prompt=SYSTEM_PROMPT,
            settings=settings,
        )
    except (ValueError, OSError) as exc:
        parser.exit(2, f"配置错误: {exc}\n")

    print("=" * 60)
    print("  智能填表助手 (Agent Loop 架构)")
    print("  支持记忆、技能加载与子任务")
    print("  输入 'quit' / 'exit' / '退出' 结束对话")
    print("  输入 'reset' / '重置' 清空对话历史（保留记忆）")
    print("  输入 'memory' / '记忆' 查看记忆索引")
    print("  输入 'skills' / '技能' 查看可用技能")
    print("=" * 60)

    while True:
        try:
            user_input = input("\n你: ").strip()

            if not user_input:
                continue

            # 退出命令
            if user_input.lower() in ("quit", "exit", "退出"):
                print("再见！")
                break

            # 重置对话
            if user_input.lower() in ("reset", "重置"):
                agent.reset()
                continue

            # 查看记忆索引
            if user_input.lower() in ("memory", "记忆"):
                memory_index = agent.memory.get_memory_index()
                if memory_index:
                    print(memory_index)
                else:
                    print("[记忆] 暂无记忆。对话结束后会自动提取记忆。")
                continue

            # 查看可用技能
            if user_input.lower() in ("skills", "技能"):
                skills = agent.skill_loader.list_skills()
                if skills:
                    print(f"[技能] 已加载 {len(skills)} 个技能：")
                    for name in skills:
                        info = agent.skill_loader.registry[name]
                        print(f"  - {name}: {info['description']}")
                else:
                    print("[技能] 未找到技能文件，请检查 skills/ 目录。")
                continue

            # 运行 Agent Loop
            current, outputs = outputs, None
            agent.run(user_input, outputs=current)
            if len(agent.messages) > 2:
                print("\n[提示] 如需开始新任务，请输入 'reset' 清空对话历史。")
        except EOFError:
            print("\n\n再见！")
            break
        except KeyboardInterrupt:
            print("\n\n再见！")
            break
        except Exception as e:
            print(f"\n[错误] {e}")


if __name__ == "__main__":
    raise SystemExit(main())
