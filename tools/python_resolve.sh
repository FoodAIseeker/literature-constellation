#!/bin/bash
# 找一个能用的 Python：3.10 以上，且能导入指定的包
# 用法：
#   . tools/python_resolve.sh
#   PY=$(wxh_find_python "$PWD")                       # 只要版本够
#   PY=$(wxh_find_python "$PWD" "paperfish,fitz,numpy")  # 版本与依赖都要
# 找不到时输出为空

wxh_python_candidates() {
  local root="$1"
  printf '%s\n' \
    "$root/.venv/bin/python" \
    "/opt/miniconda3/bin/python3" \
    "/opt/miniconda3/envs/"*"/bin/python3" \
    "/opt/homebrew/bin/python3" \
    "/usr/local/bin/python3" \
    "/Library/Frameworks/Python.framework/Versions/"*"/bin/python3" \
    "$(command -v python3 2>/dev/null)"
}

wxh_find_python() {
  local root="$1" need="${2:-}" p list
  list=$(wxh_python_candidates "$root")
  while IFS= read -r p; do
    [ -n "$p" ] && [ -x "$p" ] || continue
    "$p" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null || continue
    if [ -n "$need" ]; then
      ( cd "$root" && "$p" -c "import $need" ) >/dev/null 2>&1 || continue
    fi
    printf '%s\n' "$p"
    return 0
  done <<< "$list"
  return 1
}
