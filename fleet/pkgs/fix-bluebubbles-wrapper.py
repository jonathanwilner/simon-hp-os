#!/usr/bin/env python3
"""Repair Nixpkgs BlueBubbles wrapper LD_LIBRARY_PATH and inject AMD GC>=11.7 (gfx1170) Zink routing."""
import pathlib
import re
import sys


def main() -> None:
    src_path, dst_path, base_dir, sqlite_dir, amd_env = sys.argv[1:6]
    text = pathlib.Path(src_path).read_text(encoding="utf-8")

    # 1. Fix upstream Nixpkgs bluebubbles-2.1.1 unexpanded '$out/app/bluebubbles/lib'
    text = text.replace("$out/app/bluebubbles/lib", f"{base_dir}/app/bluebubbles/lib")

    # 2. Strip literal '"' quotes accidentally embedded inside LD_LIBRARY_PATH entries
    text = re.sub(r"""'"(/nix/store/[^"']+)"'""", r"'\1'", text)

    # 3. Inject guaranteed libobjectbox/sqlite LD_LIBRARY_PATH + AMD GC >= 11.7 (gfx1170) Zink hook before exec
    hook = (
        f'export LD_LIBRARY_PATH="{base_dir}/app/bluebubbles/lib:{sqlite_dir}/lib${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        f'if [ -z "${{MESA_LOADER_DRIVER_OVERRIDE:-}}" ] && [ -x "{amd_env}" ]; then\n'
        '  while IFS="=" read -r _k _v; do\n'
        '    [ -n "$_k" ] && [ -n "$_v" ] && export "$_k=$_v"\n'
        '  done <<EOF_AMD_GFX\n'
        f'$("{amd_env}")\n'
        'EOF_AMD_GFX\n'
        'fi\n'
    )

    lines = text.splitlines(keepends=True)
    insert_idx = next((i for i, ln in enumerate(lines) if ln.lstrip().startswith("exec ")), len(lines))
    lines.insert(insert_idx, hook)

    out = pathlib.Path(dst_path)
    out.write_text("".join(lines), encoding="utf-8")
    out.chmod(0o755)


if __name__ == "__main__":
    main()
