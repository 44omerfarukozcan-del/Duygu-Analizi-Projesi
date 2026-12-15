#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="/root/Duygu-Analizi-Projesi"
BACKUP_FILE="/root/settings_canli_yedek_$(date +%Y%m%d_%H%M%S).py"

cd "$PROJECT_DIR"

echo "==> 1. Mevcut canli settings.py yedekleniyor: $BACKUP_FILE"
cp core/settings.py "$BACKUP_FILE"

echo "==> 2. Mevcut PostgreSQL ve Resend bilgileri okunuyor..."
python3 - "$BACKUP_FILE" << 'PYEOF'
import re, sys
from pathlib import Path

backup = Path(sys.argv[1]).read_text(encoding='utf-8', errors='ignore')
views_path = Path('analyzer/views.py')
views_txt = views_path.read_text(encoding='utf-8', errors='ignore') if views_path.exists() else ''

env_path = Path('.env')
env = {}
if env_path.exists():
    for line in env_path.read_text(encoding='utf-8', errors='ignore').splitlines():
        if '=' in line and not line.strip().startswith('#'):
            k, v = line.split('=', 1)
            env[k.strip()] = v.strip()

env.setdefault('DJANGO_DEBUG', 'False')
env.setdefault('GEMINI_MODEL', 'gemini-3.1-flash-lite')
env.setdefault('AI_ENABLE_LOCAL_BERT', 'True')

if 'postgresql' in backup:
    env['DB_ENGINE'] = 'postgresql'
    db_block = backup[backup.find('DATABASES'):backup.find('AUTH_PASSWORD_VALIDATORS')]
    for field, key in [('NAME', 'DB_NAME'), ('USER', 'DB_USER'), ('PASSWORD', 'DB_PASSWORD'), ('HOST', 'DB_HOST'), ('PORT', 'DB_PORT')]:
        m = re.search(rf"['\"]{field}['\"]\s*:\s*['\"]([^'\"]+)['\"]", db_block)
        if m and key not in env:
            env[key] = m.group(1)

for src in (backup, views_txt):
    m = re.search(r"re_[A-Za-z0-9_]{16,}", src)
    if m and 'RESEND_API_KEY' not in env:
        env['RESEND_API_KEY'] = m.group(0)

lines = [f"{k}={v}" for k, v in env.items()]
env_path.write_text("\n".join(lines) + "\n", encoding='utf-8')
print("    .env guncellendi. Bulunan anahtarlar:", ", ".join(env.keys()))
PYEOF

if [ -n "${1:-}" ]; then
    if grep -q "^GEMINI_API_KEY=" .env; then
        sed -i "s|^GEMINI_API_KEY=.*|GEMINI_API_KEY=$1|" .env
    else
        echo "GEMINI_API_KEY=$1" >> .env
    fi
    echo "==> GEMINI_API_KEY .env dosyasina islendi."
fi

echo "==> 3. GitHub'dan en guncel kodlar cekiliyor..."
git stash --include-untracked || true
git pull origin main

echo "==> 4. Veritabani migration ve statik dosyalar uygulaniyor..."
./venv/bin/python manage.py migrate --noinput
./venv/bin/python manage.py collectstatic --noinput

echo "==> 5. Gunicorn yeniden baslatiliyor..."
systemctl restart gunicorn
systemctl status gunicorn --no-pager -l | head -n 20

echo "==> TAMAMLANDI! https://kurumsesi.com guncellendi."
