from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.utils import timezone

from analyzer.ai_service import analyze_feedback_advanced, analyze_short_comment, evaluate_admin_reply
from analyzer.models import Feedback, FeedbackComment, Institution, UserProfile


DEMO_INSTITUTIONS = [
    ('Samsun Üniversitesi', 'samsun.edu.tr', 'https://samsun.edu.tr', 'samuadmin', 'Samu1234!'),
    ('Ondokuzmayıs Üniversitesi', 'omu.edu.tr', 'https://omu.edu.tr', 'omuadmin', 'Omu1234!'),
    ('Ticaret ve Sanayi Odası Ortaokulu', '', '', 'ticaretadmin', 'Ticaret1234!'),
]

DEMO_FEEDBACKS = {
    'Samsun Üniversitesi': [
        ('İnternet', 'Ballıca Kampüsü mühendislik binasında öğle saatlerinde eduroam Wi-Fi bağlantısı sık sık kopuyor ve ders materyallerini indirmekte zorlanıyoruz.', 'Çözüldü', 'Bilgi İşlem birimimiz 2. kat erişim noktalarını yeniledi ve bağlantı kararlılığı sağlandı.'),
        ('Yemekhane', 'Kampüs yemekhanesinde bu dönem yemekler hem sıcak hem de oldukça lezzetli çıkıyor, personele teşekkür ederiz.', 'Çözüldü', 'Güzel değerlendirmeniz için teşekkür eder, ekibimizle paylaştığımızı bildiririz.'),
        ('Ulaşım', 'Sabah 08:00 - 08:45 arası kampüse çıkan ring araçları çok yoğun oluyor, ek sefer konulmasını rica ediyoruz.', 'İnceleniyor', 'Ulaşım koordinasyon birimimiz sabah yoğunluğunu inceleyerek ek ring planlamasına başladı.'),
        ('Kütüphane', 'Merkez kütüphanedeki çalışma ortamı oldukça sessiz ve düzenli. Sınav haftalarında saatlerin uzatılması güzel olabilir.', 'Beklemede', ''),
        ('Temizlik', 'B blok giriş katındaki lavabolarda gün sonuna doğru kağıt havlu ve sıvı sabun tükeniyor, öğleden sonra kontrol yapılabilir.', 'Beklemede', ''),
    ],
    'Ondokuzmayıs Üniversitesi': [
        ('Yemekhane', 'Kurupelit Kampüsü ana yemekhanesinde öğle saatlerinde turnike sırası kapı dışına taşıyor, ikinci servis bandı açılmalı.', 'İnceleniyor', 'Öğle yoğunluğunu azaltmak için ek servis hattı düzenlemesi planlanmaktadır.'),
        ('Kütüphane', 'Merkez kütüphanenin yenilenen çalışma salonları, hızlı interneti ve priz imkanları gerçekten harika olmuş.', 'Çözüldü', 'Değerli geri bildiriminiz için teşekkür eder, başarılar dileriz.'),
        ('Ulaşım', 'Akşam 18:00 sonrası kampüs içi ring sefer aralığı çok uzuyor, ikinci öğretim öğrencileri için sıklaştırılmalı.', 'Çözüldü', 'Akşam 18:00 - 21:30 arası ring seferleri 15 dakikada bir olacak şekilde güncellenmiştir.'),
        ('Ders Programı', 'Seçmeli ders saatlerinin dönem başlamadan en az bir hafta önce kesinleşmiş olarak ilan edilmesi planlamayı kolaylaştırır.', 'Beklemede', ''),
        ('İnternet', 'Mühendislik Fakültesi amfilerinde kalabalık derslerde Wi-Fi bağlantısı yavaşlıyor, modemlerin güçlendirilmesi gerekiyor.', 'Beklemede', ''),
    ],
    'Ticaret ve Sanayi Odası Ortaokulu': [
        ('Temizlik', 'Okul koridorları ve dersliklerin her sabah çok temiz olması biz velileri mutlu ediyor, emeği geçenlere teşekkürler.', 'Çözüldü', 'Güzel düşünceleriniz için teşekkür ederiz, hijyenik eğitim ortamı önceliğimizdir.'),
        ('Güvenlik', 'Okul çıkış saatlerinde bahçe kapısı önünde çift sıra park yapan araçlar öğrencilerin geçişini zorlaştırıyor.', 'Çözüldü', 'Çıkış saatlerinde nöbetçi yönlendirmesi artırılmış ve kapı önüne duba yerleştirilmiştir.'),
        ('Yemekhane', 'Kantin sırasında teneffüs süresi kısa olduğu için alt sınıflar zorlanıyor, ek kasa faydalı olabilir.', 'İnceleniyor', 'Kantin işletmesiyle ikinci satış noktası planlaması görüşülmektedir.'),
        ('Akademik / İdari', 'Öğretmenlerimizin destekleme kurslarında gösterdiği ilgi ve düzenli deneme takibi harika, öğrenciler çok motive.', 'Beklemede', ''),
        ('Ders Programı', 'Haftalık kulüp ve etüt programı değişikliklerinin birkaç gün önceden paylaşılması veli planlaması için rahat olacaktır.', 'Beklemede', ''),
    ],
}


class Command(BaseCommand):
    help = "Bos veritabanini Ubuntu/Docker sunumu icin ornek kurumlar, yonetici ve 15 Turkce kayitla doldurur."

    def handle(self, *args, **options):
        if not User.objects.filter(username='admin').exists():
            User.objects.create_superuser('admin', 'admin@kurumsesi.com', 'Admin1234!')
            self.stdout.write("Superuser olusturuldu: admin / Admin1234!")

        member, created_m = User.objects.get_or_create(
            username='ogrenci_demo',
            defaults={'email': 'ogrenci@samsun.edu.tr', 'is_active': True},
        )
        if created_m:
            member.set_password('Ogrenci1234!')
            member.save()
        prof_m, _ = UserProfile.objects.get_or_create(user=member)
        prof_m.is_email_verified = True
        prof_m.save(update_fields=['is_email_verified'])

        if Institution.objects.exists() and Feedback.objects.exists():
            self.stdout.write("Veritabaninda zaten veri mevcut, seed atlandi.")
            return

        for name, domain, url, mgr_user, mgr_pass in DEMO_INSTITUTIONS:
            inst, _ = Institution.objects.get_or_create(
                name=name,
                defaults={
                    'domain': domain,
                    'website_url': url,
                    'is_active': True,
                    'is_verified': True,
                    'verified_at': timezone.now(),
                },
            )
            u, u_created = User.objects.get_or_create(
                username=mgr_user,
                defaults={'email': f"yetkili@{domain or 'kurumsesi.com'}", 'is_active': True},
            )
            if u_created:
                u.set_password(mgr_pass)
                u.save()
            prof, _ = UserProfile.objects.get_or_create(user=u)
            prof.institution = inst
            prof.is_email_verified = True
            prof.save(update_fields=['institution', 'is_email_verified'])

            for idx, (cat, text, status, admin_note) in enumerate(DEMO_FEEDBACKS[name], 1):
                res = analyze_feedback_advanced(text, cat, inst.name)
                fb = Feedback.objects.create(
                    institution=inst,
                    author=member if idx % 2 == 1 else None,
                    category=cat,
                    text=text,
                    sentiment=res['sentiment'],
                    score=res['score'],
                    student_email=f"kullanici{idx}@{domain or 'eposta.com'}",
                    status=status,
                    admin_note=admin_note or None,
                    is_verified_submission=True,
                    is_public=True,
                    target_url=url,
                    ai_summary=res['summary'],
                    ai_solution=res['solution'],
                    ai_accuracy_true=res['accuracy_true'],
                    ai_accuracy_false=res['accuracy_false'],
                    ai_consistency_score=res['consistency_score'],
                    ai_consistency_note=res['consistency_note'],
                    ai_urgency=res['urgency'],
                    ai_engine=res['engine'],
                )
                if admin_note:
                    ev = evaluate_admin_reply(fb.text, fb.category, inst.name, admin_note, status)
                    fb.admin_reply_accuracy_true = ev['accuracy_true']
                    fb.admin_reply_accuracy_false = ev['accuracy_false']
                    fb.admin_reply_evaluation = ev['evaluation']
                    fb.save(update_fields=['admin_reply_accuracy_true', 'admin_reply_accuracy_false', 'admin_reply_evaluation'])
                if idx == 1:
                    c_txt = "Hızlı dönüş ve çözüm için teşekkür ederiz."
                    c_ai = analyze_short_comment(c_txt)
                    FeedbackComment.objects.create(
                        feedback=fb,
                        user=member,
                        text=c_txt,
                        sentiment=c_ai['sentiment'],
                        ai_accuracy_true=c_ai['accuracy_true'],
                        ai_accuracy_false=c_ai['accuracy_false'],
                    )

        self.stdout.write(self.style.SUCCESS(
            f"Demo verileri hazir: {Institution.objects.count()} kurum, {Feedback.objects.count()} bildirim."
        ))
