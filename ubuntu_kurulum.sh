#!/usr/bin/env bash
set -euo pipefail

echo "=== 1. Sistem ve Docker kontrol ediliyor ==="
sudo apt-get update -y
sudo apt-get install -y git docker.io curl
sudo systemctl enable --now docker

echo "=== 2. Proje indiriliyor / guncelleniyor ==="
cd "$HOME"
if [ -d "Duygu-Analizi-Projesi" ]; then
    cd Duygu-Analizi-Projesi
    git pull origin main
else
    git clone https://github.com/44omerfarukozcan-del/Duygu-Analizi-Projesi.git
    cd Duygu-Analizi-Projesi
fi

echo "=== 3. Docker imaji olusturuluyor (kurumsesi-web) ==="
sudo docker build -t kurumsesi-web .

echo "=== 4. Konteyner baslatiliyor (8000 portu) ==="
sudo docker rm -f kurumsesi-app 2>/dev/null || true
sudo docker run -d --name kurumsesi-app --restart unless-stopped -p 8000:8000 kurumsesi-web

sleep 3
echo ""
echo "=== 5. CALISAN KONTEYNER VE UBUNTU IP BILGISI ==="
sudo docker ps
IP_ADDR=$(hostname -I | awk '{print $1}')
echo ""
echo "Ubuntu icinden acmak icin : http://localhost:8000"
echo "Windows'tan acmak icin    : http://${IP_ADDR}:8000"
echo "Yonetici girisi           : http://localhost:8000/login/  (admin / Admin1234! veya samuadmin / Samu1234!)"
