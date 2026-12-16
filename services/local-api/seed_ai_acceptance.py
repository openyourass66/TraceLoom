"""Seed the acceptance library with realistic sample content for AI workflows.

Run from the project root:

    python services/local-api/seed_ai_acceptance.py --data-dir <library>

Everything created here carries the tag ``验收样例`` so it can be found and
removed later.  The script is idempotent: existing sample titles are skipped.
It never contacts a cloud provider.
"""

from argparse import ArgumentParser
from pathlib import Path
import json
import sys

from workspace_test import backend, call

SAMPLE_TAG = "验收样例"
FOLDERS = [
    ("项目资料", None),
    ("学习笔记", None),
    ("生活随记", None),
]
ENTRIES = [
    {
        "kind": "note",
        "title": "知迹 数据备份方案",
        "event_date": "2026-12-08",
        "tags": ["备份", "架构", SAMPLE_TAG],
        "folder": "项目资料",
        "body": (
            "# 数据备份方案\n\n"
            "- 每天深夜做一次增量备份，保留最近 7 份。\n"
            "- 备份文件同目录保存，恢复前先用临时库演练。\n"
            "- 加密密钥保存在系统凭据里，不进入资料库。\n"
            "- 验收标准：备份后重启应用仍能看到同样的条目与版本历史。\n"
        ),
    },
    {
        "kind": "note",
        "title": "知迹 数据备份方案（草稿）",
        "event_date": "2026-12-09",
        "tags": ["备份", SAMPLE_TAG],
        "folder": "项目资料",
        "body": (
            "# 数据备份方案草稿\n\n"
            "每天深夜做一次增量备份，保留最近 7 份；备份文件放同目录，"
            "恢复前先用临时库演练；密钥放系统凭据，不放进资料库。\n"
            "验收标准是备份后重启应用还能看到同样的条目和版本历史。\n"
        ),
    },
    {
        "kind": "note",
        "title": "模型预算与脱敏约定",
        "event_date": "2026-12-07",
        "tags": ["AI", "预算", SAMPLE_TAG],
        "folder": "学习笔记",
        "body": (
            "# 模型预算与脱敏\n\n"
            "- 所有云端请求都要先预览，显示服务商、模型、预计点数。\n"
            "- 私密和高度私密内容不出本机。\n"
            "- 发送前对手机号、邮箱、证件号做本机脱敏，预览里可见替换结果。\n"
            "- 每月预算按点计费，超额在发送前拦截。\n"
        ),
    },
    {
        "kind": "note",
        "title": "人物关系与时间线维护",
        "event_date": "2026-12-06",
        "tags": ["关系", "时间线", SAMPLE_TAG],
        "folder": "学习笔记",
        "body": (
            "# 人物关系与时间线\n\n"
            "人物卡保留称呼、别名和备注；关系需要双向确认；"
            "时间线按事件日期排序，可以按人物筛选。\n"
            "每季度回顾一次改名和关系变化。\n"
        ),
    },
    {
        "kind": "journal",
        "title": "联调前的准备",
        "event_date": "2026-12-10",
        "tags": ["项目甲", "联调", SAMPLE_TAG],
        "body": (
            "# 联调前的准备\n\n"
            "上午和周岚确认了联调接口清单，项目甲那边负责订单和退款两个域。\n"
            "下午把测试账号、网关白名单和回滚脚本都过了一遍，"
            "唯一没定的是异常单据的补偿流程。\n"
            "明天九点开始联调，预计持续到周四。\n"
        ),
    },
    {
        "kind": "journal",
        "title": "联调当天",
        "event_date": "2026-12-11",
        "tags": ["项目甲", "联调", SAMPLE_TAG],
        "body": (
            "# 联调当天\n\n"
            "九点开始联调，订单链路一次通过，退款的幂等键在重试时冲突了两次。\n"
            "周岚建议把补偿任务改成按日对账，而不是实时重试。\n"
            "下午决定：补偿流程改到下周评审，本周先上线对账脚本。\n"
            "晚上把联调结论写进了项目甲的会议纪要。\n"
        ),
    },
    {
        "kind": "journal",
        "title": "周末体检与读书",
        "event_date": "2026-12-12",
        "tags": ["生活", "体检", SAMPLE_TAG],
        "body": (
            "# 周末体检与读书\n\n"
            "早上去做了年度体检，排队时间比预想的长。\n"
            "下午读了《置身事内》第三章，记下两个问题：地方债的约束从哪里来，"
            "以及土地财政和人口流动的关系。\n"
        ),
    },
    {
        "kind": "journal",
        "title": "家庭安排（私密）",
        "event_date": "2026-12-09",
        "tags": ["家庭", SAMPLE_TAG],
        "privacy_level": "private",
        "body": "# 家庭安排\n\n周末陪父母去医院复查，需要提前预约。\n",
    },
]


def seed(port: int) -> dict:
    existing = {entry["title"]: entry for entry in call(port, "GET", "/entries")}
    created = {}
    folder_ids = {}
    for name, parent in FOLDERS:
        current = call(port, "GET", "/knowledge/folders")["folders"]
        match = next((folder for folder in current if folder["name"] == name), None)
        if match is None:
            payload = {"name": name}
            if parent:
                payload["parent_id"] = folder_ids.get(parent) or next(
                    folder["id"] for folder in current if folder["name"] == parent
                )
            match = call(port, "POST", "/knowledge/folders", payload, expect=201)
            match = next(folder for folder in match["folders"] if folder["name"] == name)
        folder_ids[name] = match["id"]

    for entry in ENTRIES:
        item = existing.get(entry["title"])
        if item is None:
            body = {key: value for key, value in entry.items() if key != "folder"}
            item = call(port, "POST", "/entries", body, expect=201)
            created[item["title"]] = item
        if entry.get("folder"):
            call(port, "POST", f"/knowledge/folders/{folder_ids[entry['folder']]}/assign",
                 {"ids": [item["id"]]})

    listed = call(port, "GET", "/entries")
    samples = [entry for entry in listed if SAMPLE_TAG in entry["tags"]]
    return {
        "created": sorted(created),
        "sample_count": len(samples),
        "folders": call(port, "GET", "/knowledge/folders")["folders"],
    }


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    arguments = parser.parse_args()
    target = Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)]
    with backend(command, arguments.data_dir) as port:
        summary = seed(port)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
