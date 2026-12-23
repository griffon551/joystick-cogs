from pathlib import Path

NL = chr(10)
BS = chr(92)
path = Path("vrchatgroupsync/vrchatgroupsync.py")
text = path.read_text(encoding="utf-8")
bad = (
    '                "or its session expired.' + NL + '"' + NL
    + '                f"Details: {exc}' + NL + '"'
)
good = (
    '                "or its session expired.' + BS + 'n"' + NL
    + '                f"Details: {exc}' + BS + 'n"'
)
if text.count(bad) != 1:
    raise SystemExit("Malformed block not found exactly once")
path.write_text(text.replace(bad, good, 1), encoding="utf-8")
print("Fix applied")
