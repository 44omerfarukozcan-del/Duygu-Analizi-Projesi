import json
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from typing import Optional, Tuple

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils import timezone

from .models import EmailVerificationCode

logger = logging.getLogger(__name__)

FREE_PERSONAL_EMAIL_DOMAINS = {
    'gmail.com', 'googlemail.com', 'hotmail.com', 'hotmail.com.tr',
    'outlook.com', 'outlook.com.tr', 'live.com', 'msn.com',
    'yahoo.com', 'yahoo.com.tr', 'yandex.com', 'yandex.ru',
    'icloud.com', 'me.com', 'proton.me', 'protonmail.com',
    'mynet.com', 'gmx.com', 'aol.com', 'mail.com',
}


def normalize_website_and_domain(raw_url: str) -> Tuple[str, str]:
    """
    Kullanıcının girdiği web bağlantısından temiz URL ve alan adı (domain) çıkarır.
    Örn: 'www.trendyol.com/yardim' -> ('https://www.trendyol.com/yardim', 'trendyol.com')
    """
    raw = (raw_url or '').strip()
    if not raw:
        return '', ''
    # Tehlikeli şemaları (javascript:, data:, file:, vb.) açıkça engelle
    low_raw = raw.lower()
    if re.match(r'^[a-z][a-z0-9+.\-]*:', low_raw) and not low_raw.startswith(('http://', 'https://')):
        return '', ''
    if not low_raw.startswith(('http://', 'https://')):
        raw = 'https://' + raw
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ('http', 'https'):
        return '', ''
    host = (parsed.netloc or '').lower().strip()
    if '@' in host:
        return '', ''
    if ':' in host:
        host = host.split(':', 1)[0]
    if host.startswith('www.'):
        host = host[4:]
    if not host or '.' not in host or ' ' in host:
        return '', ''
    clean_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path or ''}".rstrip('/')
    return clean_url, host


def validate_corporate_email(email: str, website_domain: str) -> Tuple[bool, str]:
    """
    Kurum üyeliği doğrulaması:
    - Geçici e-posta ve ücretsiz bireysel e-posta (Gmail, Hotmail vb.) kabul edilmez.
    - E-posta alan adı, kurumun web sitesinin alan adıyla eşleşmelidir (alt alan adları dahil).
    """
    clean_email = (email or '').strip().lower()
    ok, err = validate_email_domain(clean_email)
    if not ok:
        return False, err
    email_domain = clean_email.split('@')[-1]
    if email_domain in FREE_PERSONAL_EMAIL_DOMAINS:
        return False, "Kurum doğrulaması için Gmail, Hotmail gibi bireysel e-posta adresleri kullanılamaz. Kurumun resmi alan adına ait e-posta (örn: iletisim@kurumunuz.com) girin."
    if website_domain:
        site_dom = website_domain.lower().strip()
        if email_domain != site_dom and not email_domain.endswith('.' + site_dom):
            return False, f"Kurumsal e-posta alan adı (@{email_domain}), girdiğiniz web sitesi alan adıyla ({site_dom}) eşleşmiyor."
    return True, ""


def _send_email(subject: str, text_body: str, to_email: str, html_body: Optional[str] = None) -> None:
    """
    Canlı sunucuda (Contabo vb. SMTP engelli ortamlarda) .env içinde RESEND_API_KEY tanımlıysa
    Resend HTTP API kullanır; aksi halde mevcut Gmail SMTP üzerinden gönderir.
    """
    resend_key = getattr(settings, 'RESEND_API_KEY', '').strip()
    if resend_key:
        payload = {
            'from': getattr(settings, 'RESEND_FROM_EMAIL', 'Kurum Sesi <bildirim@kurumsesi.com>'),
            'to': [to_email],
            'subject': subject,
            'text': text_body,
        }
        if html_body:
            payload['html'] = html_body
        req = urllib.request.Request(
            'https://api.resend.com/emails',
            data=json.dumps(payload).encode('utf-8'),
            headers={
                'Authorization': f'Bearer {resend_key}',
                'Content-Type': 'application/json',
                'User-Agent': 'KurumSesi/1.0',
            },
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Resend HTTP {resp.status}")
        return

    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to_email],
    )
    if html_body:
        msg.attach_alternative(html_body, "text/html")
    msg.send(fail_silently=False)

BANNED_EMAIL_DOMAINS = {
    'yopmail.com', 'tempmail.com', 'temp-mail.org', '10minutemail.com',
    'guerrillamail.com', 'mailinator.com', 'throwawaymail.com',
    'sharklasers.com', 'trashmail.com', 'getnada.com', 'dispostable.com',
    'maildrop.cc', 'fakeinbox.com', 'mohmal.com',
}


def validate_email_domain(email: str) -> Tuple[bool, str]:
    clean = (email or '').strip().lower()
    if not clean or '@' not in clean or '.' not in clean.split('@')[-1]:
        return False, "Lütfen geçerli bir e-posta adresi girin."
    domain = clean.split('@')[-1]
    if domain in BANNED_EMAIL_DOMAINS:
        return False, "Geçici veya sahte e-posta adresleri kullanılamaz. Lütfen gerçek bir e-posta adresi girin."
    return True, ""


def generate_six_digit_code() -> str:
    return f"{secrets.randbelow(900000) + 100000:06d}"


def create_and_send_verification_code(
    email: str,
    purpose: str,
    user=None,
    institution=None,
    cooldown_seconds: int = 30,
) -> Tuple[bool, str, Optional[EmailVerificationCode]]:
    """
    6 haneli doğrulama kodu üretir, veritabanına kaydeder ve e-posta üzerinden gönderir.
    """
    clean_email = (email or '').strip().lower()
    ok, err = validate_email_domain(clean_email)
    if not ok:
        return False, err, None

    # Spam koruması: aynı e-posta ve amaç için kısa bekleme süresi
    recent = EmailVerificationCode.objects.filter(
        email=clean_email,
        purpose=purpose,
        created_at__gte=timezone.now() - timedelta(seconds=cooldown_seconds),
    ).first()
    if recent and not recent.is_used:
        kalan = max(1, int(cooldown_seconds - (timezone.now() - recent.created_at).total_seconds()))
        return False, f"Yeni kod istemeden önce lütfen {kalan} saniye bekleyin.", None

    # Eski kullanılmamış kodları iptal et
    EmailVerificationCode.objects.filter(
        email=clean_email,
        purpose=purpose,
        is_used=False,
    ).update(is_used=True)

    code = generate_six_digit_code()
    record = EmailVerificationCode.objects.create(
        email=clean_email,
        code=code,
        purpose=purpose,
        user=user,
        institution=institution,
        expires_at=timezone.now() + timedelta(minutes=10),
    )

    if purpose == EmailVerificationCode.PURPOSE_INSTITUTION:
        inst_name = institution.name if institution else "Kurumunuz"
        subject = f"Kurum Sesi - Mavi Tik Kurumsal Doğrulama Kodu: {code}"
        title = f"{inst_name} — Resmi Kurum Hesabı Doğrulaması"
        intro = (
            f"{inst_name} adına resmi kurum üyeliğinizi doğrulamak ve mavi tikli 'Doğrulanmış Hesap' rozetiyle "
            f"kullanıcı yorumlarına yanıt verebilmek için 6 haneli doğrulama kodunuz:"
        )
    elif purpose == EmailVerificationCode.PURPOSE_REGISTER:
        subject = f"Kurum Sesi - Üyelik Doğrulama Kodunuz: {code}"
        title = "Üyelik E-Posta Doğrulaması"
        intro = "Kurum Sesi topluluğuna hoş geldiniz! Hesabınızı aktifleştirmek ve kurum akışlarında yorum/gönderi paylaşabilmek için doğrulama kodunuz:"
    else:
        subject = f"Kurum Sesi - Şikayet Gönderim Doğrulama Kodunuz: {code}"
        title = "Hızlı Şikayet / Geri Bildirim Doğrulama Kodu"
        intro = "Üyelik oluşturmadan şikayet veya geri bildiriminizi güvenle iletebilmek için tek kullanımlık doğrulama kodunuz:"

    text_body = (
        f"Merhaba,\n\n{intro}\n\n"
        f"Doğrulama Kodunuz: {code}\n\n"
        f"Bu kod 10 dakika boyunca geçerlidir. İşlemi siz başlatmadıysanız bu e-postayı dikkate almayabilirsiniz.\n\n"
        f"Kurum Sesi Platformu"
    )

    html_body = f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 520px; margin: 0 auto; background: #f8fafc; padding: 24px; border-radius: 12px;">
        <div style="background: #0d6efd; color: #ffffff; padding: 18px 24px; border-radius: 10px 10px 0 0; text-align: center;">
            <h2 style="margin: 0; font-size: 20px;">Kurum Sesi</h2>
            <p style="margin: 4px 0 0; font-size: 13px; opacity: 0.9;">{title}</p>
        </div>
        <div style="background: #ffffff; padding: 24px; border-radius: 0 0 10px 10px; border: 1px solid #e2e8f0;">
            <p style="color: #334155; font-size: 15px; line-height: 1.6;">{intro}</p>
            <div style="text-align: center; margin: 24px 0;">
                <span style="display: inline-block; font-size: 32px; letter-spacing: 8px; font-weight: 700; color: #0d6efd; background: #eff6ff; padding: 14px 28px; border-radius: 10px; border: 2px dashed #93c5fd;">
                    {code}
                </span>
            </div>
            <p style="color: #64748b; font-size: 13px; text-align: center;">
                Bu kod <strong>10 dakika</strong> boyunca geçerlidir ve tek kullanımlıktır.
            </p>
        </div>
    </div>
    """

    try:
        _send_email(subject=subject, text_body=text_body, to_email=clean_email, html_body=html_body)
        return True, f"6 haneli doğrulama kodu {clean_email} adresine gönderildi.", record
    except Exception as exc:
        logger.exception("E-posta doğrulama kodu gönderim hatası: %s", exc)
        record.is_used = True
        record.save(update_fields=['is_used'])
        return False, f"E-posta gönderilemedi. Lütfen e-posta ayarlarınızı kontrol edin: {exc}", None


def verify_code(email: str, code: str, purpose: str) -> Tuple[bool, str, Optional[EmailVerificationCode]]:
    clean_email = (email or '').strip().lower()
    clean_code = (code or '').strip()

    if not clean_email or not clean_code:
        return False, "E-posta adresi ve 6 haneli doğrulama kodu gereklidir.", None

    record = EmailVerificationCode.objects.filter(
        email=clean_email,
        purpose=purpose,
        is_used=False,
    ).order_by('-created_at').first()

    if not record:
        return False, "Bu e-posta adresi için aktif bir doğrulama kodu bulunamadı. Lütfen yeni kod isteyin.", None

    if timezone.now() > record.expires_at:
        record.is_used = True
        record.save(update_fields=['is_used'])
        return False, "Doğrulama kodunun süresi dolmuş (10 dakika). Lütfen yeni kod isteyin.", None

    if record.attempts >= 5:
        record.is_used = True
        record.save(update_fields=['is_used'])
        return False, "Çok fazla hatalı deneme yapıldı. Lütfen yeni doğrulama kodu isteyin.", None

    if record.code != clean_code:
        record.attempts += 1
        record.save(update_fields=['attempts'])
        kalan = max(0, 5 - record.attempts)
        return False, f"Doğrulama kodu hatalı! Kalan deneme hakkı: {kalan}", None

    record.is_used = True
    record.save(update_fields=['is_used'])
    return True, "Doğrulama başarılı.", record


def send_feedback_resolved_email(feedback) -> bool:
    if not feedback.student_email:
        return False
    subject = f"{feedback.institution.name} - Bildiriminiz Çözüldü ({feedback.tracking_code})"
    body = (
        f"Merhaba,\n\n"
        f"{feedback.institution.name} kurumuna iletmiş olduğunuz bildirim yönetim tarafından incelenmiş ve çözülmüştür.\n\n"
        f"Takip Kodu: {feedback.tracking_code}\n"
        f"Kategori: {feedback.category}\n"
        f"İletilen Mesaj: {feedback.text}\n"
        f"Yönetici Yanıtı: {feedback.admin_note or 'Belirtilmedi'}\n\n"
        f"İyi günler dileriz.\nKurum Sesi Platformu"
    )
    try:
        _send_email(subject=subject, text_body=body, to_email=feedback.student_email)
        return True
    except Exception as exc:
        logger.warning("Çözüldü bilgilendirme e-postası gönderilemedi: %s", exc)
        return False
