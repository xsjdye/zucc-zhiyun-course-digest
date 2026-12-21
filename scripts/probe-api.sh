#!/usr/bin/env bash
# 智云课堂 API 探测脚本 —— 只读探测，不提交任何作业、不修改任何数据
#
# 目的：在写自动化脚本之前，先确认三件事
#   1. 检查 token 或 Authorization 请求头对应的响应
#   2. 附带课堂页面的 Origin / Referer
#   3. 三个端点是否返回列表（课程安排 / PPT 列表 / 语音转录）
#
# 用法：
#   bash scripts/probe-api.sh  # 可选环境变量 CID、SID 指定自己的课程和课时，需 Python 3
#   脚本会让你粘贴 token（不回显、不写入任何文件、不会出现在输出里）
#
# 跑完把【输出】整段贴回来即可 —— 输出里不含 token。

set +x
set -u

BASE="https://yjapi.hzcu.edu.cn"
ORIGIN="https://classroom.hzcu.edu.cn"

echo "════════════════════════════════════════════════════════"
echo " 智云课堂 API 探测（只读）"
echo "════════════════════════════════════════════════════════"
echo
printf '请把 token 粘贴到下面（输入不回显，按回车结束）：\ntoken> '
IFS= read -rs TK
echo
if [ -z "${TK:-}" ]; then echo "❌ 没输入 token，退出"; exit 1; fi
echo "  （已收到 ${#TK} 个字符的 token，不会打印它）"
echo

# 响应仅用于本机结构检查，退出时删除。
umask 077
response=$(mktemp) || exit 1
trap 'rm -f "$response"' EXIT
trap 'exit 1' INT TERM HUP
if [[ "$TK" == *$'\r'* ]]; then exit 1; fi

probe() {
  local label="$1" url="$2"
  echo "────────────────────────────────────────────────────────"
  echo "【${label}】"
  for h in "token: $TK" "Authorization: Bearer $TK" "Authorization: $TK"; do
    local hname="${h%%:*}"
    local code size
    code=$(printf '%s\n' "$h" | curl -q -s -o "$response" -w '%{http_code}' \
      --max-time 20 -H @- -H "Origin: $ORIGIN" -H "Referer: $ORIGIN/" \
      -H "User-Agent: Mozilla/5.0" "$url") || continue
    size=$(wc -c < "$response" | tr -d ' ')
    printf "  %-14s → HTTP %-4s  响应 %-6s 字节\n" "[$hname]" "$code" "$size"
    if [ "$code" = 200 ] && python3 - "$response" <<'PYTHON'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        data = json.load(handle)
    result = data.get("result", data)
    valid = data.get("success") is not False and isinstance(result.get("list"), list)
except (OSError, ValueError, AttributeError):
    valid = False
sys.exit(0 if valid else 1)
PYTHON
    then
      echo "  已收到列表响应 [$hname]"
      return 0
    fi
  done
  echo "  未收到有效列表，请确认登录状态及接口参数"
  return 1
}

status=0
probe "get-week-schedules" "$BASE/courseapi/v2/schedule/get-week-schedules" || status=1
if [[ -n "${CID:-}" && -n "${SID:-}" ]]; then
  [[ "$CID" =~ ^[0-9]+$ && "$SID" =~ ^[0-9]+$ ]] || exit 1
  probe "search-ppt" "$BASE/courseapi/v2/schedule/search-ppt?course_id=$CID&sub_id=$SID" || status=1
  probe "search-trans-result" "$BASE/courseapi/v3/web-socket/search-trans-result?sub_id=$SID" || status=1
fi
exit "$status"
