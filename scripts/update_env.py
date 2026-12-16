import argparse
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--token", required=True)
parser.add_argument("--client-id", default="")
args = parser.parse_args()

env_path = Path(__file__).resolve().parent.parent / ".env"
lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []

token_keys = {"DHAN_ACCESS_TOKEN"}
client_keys = {"DHAN_CLIENT_CODE"}

new_lines = []
updated_token = False
updated_client = False

for line in lines:
    s = line.strip()
    if "=" in s and not s.startswith("#"):
        k = s.split("=", 1)[0].strip()
        if k in token_keys:
            new_lines.append(f"{k}={args.token.strip()}")
            updated_token = True
            continue
        if args.client_id.strip() and k in client_keys:
            new_lines.append(f"{k}={args.client_id.strip()}")
            updated_client = True
            continue
    new_lines.append(line)

if not updated_token:
    new_lines.append(f"DHAN_ACCESS_TOKEN={args.token.strip()}")
if args.client_id.strip() and not updated_client:
    new_lines.append(f"DHAN_CLIENT_CODE={args.client_id.strip()}")

env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
print("Updated Dhan credentials in .env.")
