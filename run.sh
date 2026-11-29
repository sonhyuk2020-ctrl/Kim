#!/usr/bin/env sh
# Finviz Tool - 미국 전 상장사 실시간 조회 (Mac / Linux)
cd "$(dirname "$0")" || exit 1

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
done

if [ -z "$PY" ]; then
  echo "Python 3 가 필요합니다. https://www.python.org/downloads/ 에서 설치하세요."
  exit 1
fi

echo ""
echo "  Finviz Tool - 미국 전 상장사 실시간 조회"
echo "  서버를 시작하고 브라우저를 엽니다. Ctrl+C 로 종료합니다."
echo ""
exec "$PY" server.py "$@"
