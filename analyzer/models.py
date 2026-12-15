import random
import string
from datetime import timedelta

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


def generate_tracking_code():
    return ''.join(random.choices(string.ascii_uppercase + string.digits, k=8))


class Institution(models.Model):
    name = models.CharField(max_length=200, verbose_name="Kurum/Üniversite/Marka Adı")
    is_active = models.BooleanField(default=True, verbose_name="Aktif")
    website_url = models.URLField(max_length=300, blank=True, default='', verbose_name="Web Sitesi")
    domain = models.CharField(max_length=255, blank=True, default='', db_index=True, verbose_name="Alan Adı (Domain)")
    is_verified = models.BooleanField(default=False, verbose_name="Doğrulanmış Kurum (Mavi Tik)")
    official_email = models.EmailField(max_length=254, blank=True, default='', verbose_name="Kurumsal E-Posta")
    verified_at = models.DateTimeField(null=True, blank=True, verbose_name="Doğrulama Tarihi")
    created_by_community = models.BooleanField(default=False, verbose_name="Kullanıcı Tarafından Eklendi")

    def __str__(self):
        return f"{self.name} ✓" if self.is_verified else self.name


class UserProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    institution = models.ForeignKey(
        Institution,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name="Bağlı Olduğu Kurum",
    )
    is_email_verified = models.BooleanField(default=False, verbose_name="E-Posta Doğrulandı")
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    @property
    def is_institution_admin(self):
        return self.institution_id is not None

    def __str__(self):
        if self.institution:
            return f"{self.user.username} - {self.institution.name}"
        durum = "Doğrulanmış Üye" if self.is_email_verified else "Doğrulanmamış Üye"
        return f"{self.user.username} ({durum})"


class Feedback(models.Model):
    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, verbose_name="İlgili Kurum")
    author = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='feedbacks',
        verbose_name="Gönderen Üye",
    )
    category = models.CharField(max_length=100)
    text = models.TextField()
    sentiment = models.CharField(max_length=20)
    score = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)

    tracking_code = models.CharField(max_length=10, unique=True, default=generate_tracking_code)
    status = models.CharField(max_length=50, default='Beklemede')
    admin_note = models.TextField(blank=True, null=True)
    student_email = models.EmailField(max_length=254, blank=True, null=True, verbose_name="Öğrenci E-Posta")

    is_verified_submission = models.BooleanField(default=True, verbose_name="Doğrulanmış Gönderim")
    is_public = models.BooleanField(default=True, verbose_name="Kurum Akışında Göster")

    # KVKK / Kişisel Bilgi (PII) Koruması
    contains_personal_info = models.BooleanField(default=False, verbose_name="Kişisel Bilgi İçeriyor (KVKK)")
    privacy_reason = models.CharField(max_length=300, blank=True, default='', verbose_name="Gizlilik / KVKK Nedeni")
    target_url = models.URLField(max_length=400, blank=True, default='', verbose_name="İlgili Web Bağlantısı")

    # Gelişmiş Yapay Zeka Analizi ve Kuruma Çözüm Önerisi
    ai_summary = models.TextField(blank=True, default='', verbose_name="Yapay Zeka Değerlendirmesi")
    ai_solution = models.TextField(blank=True, default='', verbose_name="Kuruma Çözüm Önerisi")
    ai_accuracy_true = models.FloatField(default=0.0, verbose_name="AI Doğruluk / Güven (%)")
    ai_accuracy_false = models.FloatField(default=0.0, verbose_name="AI Yanılma Payı (%)")
    ai_consistency_score = models.FloatField(default=0.0, verbose_name="Somutluk / Tutarlılık (%)")
    ai_consistency_note = models.CharField(max_length=300, blank=True, default='', verbose_name="Tutarlılık Notu")
    ai_urgency = models.CharField(max_length=20, blank=True, default='Orta', verbose_name="Öncelik")
    ai_engine = models.CharField(max_length=60, blank=True, default='Hibrit', verbose_name="Analiz Motoru")

    # Yönetici Yanıtı AI Doğruluk Değerlendirmesi
    admin_reply_accuracy_true = models.FloatField(null=True, blank=True, verbose_name="Yanıt Doğruluk (%)")
    admin_reply_accuracy_false = models.FloatField(null=True, blank=True, verbose_name="Yanıt Eksiklik (%)")
    admin_reply_evaluation = models.TextField(blank=True, default='', verbose_name="Yanıt AI Değerlendirmesi")

    @property
    def display_author(self):
        if self.author:
            return f"@{self.author.username}"
        if self.student_email and '@' in self.student_email:
            local, domain = self.student_email.split('@', 1)
            prefix = local[:2] if len(local) >= 2 else local[:1]
            return f"{prefix}***@{domain}"
        return "Doğrulanmış Kullanıcı"

    @property
    def effective_accuracy_true(self):
        if self.ai_accuracy_true > 0:
            return round(self.ai_accuracy_true, 1)
        return round(min(max(self.score or 0.0, 0.0), 100.0), 1)

    @property
    def effective_accuracy_false(self):
        if self.ai_accuracy_true > 0:
            return round(self.ai_accuracy_false, 1)
        return round(max(0.0, 100.0 - self.effective_accuracy_true), 1)

    def __str__(self):
        return f"{self.tracking_code} - {self.institution.name}"


class FeedbackComment(models.Model):
    feedback = models.ForeignKey(Feedback, on_delete=models.CASCADE, related_name='comments', verbose_name="İlgili Bildirim")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='feedback_comments', verbose_name="Yorum Yazan")
    text = models.TextField(verbose_name="Yorum")
    sentiment = models.CharField(max_length=20, blank=True, default='Nötr', verbose_name="Duygu")
    ai_accuracy_true = models.FloatField(default=0.0, verbose_name="AI Doğruluk (%)")
    ai_accuracy_false = models.FloatField(default=0.0, verbose_name="AI Yanılma Payı (%)")
    is_official_reply = models.BooleanField(default=False, verbose_name="Doğrulanmış Kurum Yanıtı")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        verbose_name = "Bildirim Yorumu"
        verbose_name_plural = "Bildirim Yorumları"

    def __str__(self):
        return f"@{self.user.username} -> {self.feedback.tracking_code}"


class EmailVerificationCode(models.Model):
    PURPOSE_QUICK_FEEDBACK = 'quick_feedback'
    PURPOSE_REGISTER = 'register'
    PURPOSE_INSTITUTION = 'institution_register'
    PURPOSE_CHOICES = [
        (PURPOSE_QUICK_FEEDBACK, 'Üyeliksiz Hızlı Şikayet'),
        (PURPOSE_REGISTER, 'Üyelik E-Posta Doğrulama'),
        (PURPOSE_INSTITUTION, 'Kurum Hesabı Doğrulama'),
    ]

    email = models.EmailField(db_index=True, verbose_name="E-Posta")
    code = models.CharField(max_length=6, verbose_name="Doğrulama Kodu")
    purpose = models.CharField(max_length=30, choices=PURPOSE_CHOICES, verbose_name="Amaç")
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='verification_codes')
    institution = models.ForeignKey(Institution, on_delete=models.CASCADE, null=True, blank=True, related_name='verification_codes')
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)
    attempts = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['-created_at']
        verbose_name = "E-Posta Doğrulama Kodu"
        verbose_name_plural = "E-Posta Doğrulama Kodları"

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(minutes=10)
        super().save(*args, **kwargs)

    def is_valid(self):
        return (not self.is_used) and self.attempts < 5 and timezone.now() <= self.expires_at

    def __str__(self):
        return f"{self.email} [{self.purpose}] - {self.code}"
