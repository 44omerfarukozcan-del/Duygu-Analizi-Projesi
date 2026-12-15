from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import EmailVerificationCode, Feedback, FeedbackComment, Institution, UserProfile


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    GEMINI_API_KEY='',
    AI_ENABLE_LOCAL_BERT=False,
)
class KurumSesiPlatformTests(TestCase):
    def setUp(self):
        self.inst_a = Institution.objects.create(name='Samsun Üniversitesi', is_active=True)
        self.inst_b = Institution.objects.create(name='Ondokuzmayıs Üniversitesi', is_active=True)

        self.manager_user = User.objects.create_user(
            username='samuadmin',
            email='samuadmin@samsun.edu.tr',
            password='Password123!',
        )
        UserProfile.objects.create(
            user=self.manager_user,
            institution=self.inst_a,
            is_email_verified=True,
        )

    def test_quick_feedback_requires_email_otp_without_account(self):
        # 1. Geçici e-posta engellenmeli
        bad_resp = self.client.post(
            reverse('send_feedback_code'),
            {'email': 'fake@yopmail.com'},
        )
        self.assertEqual(bad_resp.status_code, 400)
        self.assertFalse(bad_resp.json()['ok'])

        # 2. Gerçek e-postaya 6 haneli doğrulama kodu gönderilmeli
        ok_resp = self.client.post(
            reverse('send_feedback_code'),
            {'email': 'ogrenci@samsun.edu.tr'},
        )
        self.assertEqual(ok_resp.status_code, 200)
        self.assertTrue(ok_resp.json()['ok'])
        self.assertEqual(len(mail.outbox), 1)

        code_obj = EmailVerificationCode.objects.get(
            email='ogrenci@samsun.edu.tr',
            purpose=EmailVerificationCode.PURPOSE_QUICK_FEEDBACK,
        )
        self.assertIn(code_obj.code, mail.outbox[0].body)

        # 3. Yanlış kod ile gönderim reddedilmeli
        wrong_resp = self.client.post(reverse('student_form'), {
            'institution': self.inst_a.id,
            'category': 'Yemekhane',
            'email': 'ogrenci@samsun.edu.tr',
            'verification_code': '000000',
            'text': 'Bugün öğle yemeği çok soğuktu ve yemekhane sırası çok uzundu.',
        })
        self.assertEqual(wrong_resp.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 0)

        # 4. Doğru kod ile üyeliksiz gönderim başarılı olmalı ve AI çözüm + % doğru/yanlış üretmeli
        good_resp = self.client.post(reverse('student_form'), {
            'institution': self.inst_a.id,
            'category': 'Yemekhane',
            'email': 'ogrenci@samsun.edu.tr',
            'verification_code': code_obj.code,
            'text': 'Bugün öğle yemeği çok soğuktu ve yemekhane sırası çok uzundu, hijyen yetersizdi.',
        })
        self.assertEqual(good_resp.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 1)

        fb = Feedback.objects.first()
        self.assertIsNone(fb.author)
        self.assertEqual(fb.sentiment, 'Olumsuz')
        self.assertGreater(fb.ai_accuracy_true, 50.0)
        self.assertAlmostEqual(fb.ai_accuracy_true + fb.ai_accuracy_false, 100.0, places=1)
        self.assertGreater(fb.ai_consistency_score, 0.0)
        self.assertIn('Samsun Üniversitesi', fb.ai_solution)
        self.assertTrue(len(fb.ai_summary) > 10)

        # 5. Aynı kod ikinci kez kullanılamamalı
        reuse_resp = self.client.post(reverse('student_form'), {
            'institution': self.inst_a.id,
            'category': 'Yemekhane',
            'email': 'ogrenci@samsun.edu.tr',
            'verification_code': code_obj.code,
            'text': 'Tekrar gönderim denemesi metni.',
        })
        self.assertEqual(reuse_resp.status_code, 200)
        self.assertEqual(Feedback.objects.count(), 1)

    def test_institution_feed_isolation_and_filtering(self):
        Feedback.objects.create(
            institution=self.inst_a,
            category='İnternet',
            text='Kampüs wifi sürekli kopuyor ve çok yavaş.',
            sentiment='Olumsuz',
            score=91.0,
            ai_accuracy_true=88.0,
            ai_accuracy_false=12.0,
            ai_consistency_score=75.0,
        )
        Feedback.objects.create(
            institution=self.inst_b,
            category='Kütüphane',
            text='OMÜ kütüphanesi harika, çok temiz ve düzenli.',
            sentiment='Olumlu',
            score=94.0,
            ai_accuracy_true=92.0,
            ai_accuracy_false=8.0,
            ai_consistency_score=80.0,
        )

        # Kurum A seçildiğinde sadece Kurum A yorumları görünmeli
        resp_home = self.client.get(reverse('student_form'), {'kurum': self.inst_a.id})
        self.assertContains(resp_home, 'Kampüs wifi sürekli kopuyor')
        self.assertNotContains(resp_home, 'OMÜ kütüphanesi harika')

        resp_feed = self.client.get(reverse('institution_feed', args=[self.inst_b.id]))
        self.assertContains(resp_feed, 'OMÜ kütüphanesi harika')
        self.assertNotContains(resp_feed, 'Kampüs wifi sürekli kopuyor')

    def test_member_registration_email_verification_and_community_posting_commenting(self):
        fb = Feedback.objects.create(
            institution=self.inst_a,
            category='Ulaşım',
            text='Sabah ring otobüsleri çok geç geliyor.',
            sentiment='Olumsuz',
            score=88.0,
            ai_accuracy_true=85.0,
            ai_accuracy_false=15.0,
        )

        # Üyeliksiz misafir topluluk akışında yorum veya gönderi yazamamalı
        guest_comment = self.client.post(reverse('add_comment', args=[fb.id]), {
            'comment_text': 'Katılıyorum ben de bekledim.',
        })
        self.assertEqual(guest_comment.status_code, 302)
        self.assertIn(reverse('member_login'), guest_comment.url)
        self.assertEqual(FeedbackComment.objects.count(), 0)

        guest_post = self.client.post(reverse('create_member_feedback', args=[self.inst_a.id]), {
            'category': 'Temizlik',
            'text': 'Sınıflar çok temizdi teşekkürler.',
        })
        self.assertEqual(guest_post.status_code, 302)
        self.assertIn(reverse('member_login'), guest_post.url)

        # Üye kaydı -> e-posta doğrulama kodu gönderilmeli, kullanıcı pasif başlamalı
        reg_resp = self.client.post(reverse('member_register'), {
            'username': 'ayse_yilmaz',
            'email': 'ayse@samsun.edu.tr',
            'password': 'SecretPassword1',
            'password2': 'SecretPassword1',
        })
        self.assertRedirects(reg_resp, reverse('member_verify_email'))
        user = User.objects.get(username='ayse_yilmaz')
        self.assertFalse(user.is_active)
        self.assertFalse(user.profile.is_email_verified)
        self.assertEqual(len(mail.outbox), 1)

        # Doğrulamadan giriş yapamamalı
        login_before = self.client.post(reverse('member_login'), {
            'identifier': 'ayse@samsun.edu.tr',
            'password': 'SecretPassword1',
        })
        self.assertRedirects(login_before, reverse('member_verify_email'))

        # 6 haneli kod ile doğrulama -> aktif + otomatik giriş
        reg_code = EmailVerificationCode.objects.get(
            email='ayse@samsun.edu.tr',
            purpose=EmailVerificationCode.PURPOSE_REGISTER,
        )
        verify_resp = self.client.post(reverse('member_verify_email'), {
            'action': 'verify',
            'email': 'ayse@samsun.edu.tr',
            'code': reg_code.code,
        })
        self.assertRedirects(verify_resp, reverse('student_form'))
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertTrue(user.profile.is_email_verified)

        # Doğrulanmış üye topluluk akışında yorum yazabilmeli
        comment_resp = self.client.post(reverse('add_comment', args=[fb.id]), {
            'comment_text': 'Evet, özellikle 08:30 ringi sürekli geç kalıyor.',
        })
        self.assertEqual(comment_resp.status_code, 302)
        self.assertEqual(FeedbackComment.objects.count(), 1)
        comment = FeedbackComment.objects.first()
        self.assertEqual(comment.user, user)
        self.assertAlmostEqual(comment.ai_accuracy_true + comment.ai_accuracy_false, 100.0, places=1)

        # Doğrulanmış üye doğrudan kurum akışına yeni gönderi ekleyebilmeli
        post_resp = self.client.post(reverse('create_member_feedback', args=[self.inst_a.id]), {
            'category': 'Kütüphane',
            'text': 'Yeni çalışma salonu gerçekten harika, çok düzenli ve sessiz olmuş teşekkürler.',
        })
        self.assertEqual(post_resp.status_code, 302)
        self.assertEqual(Feedback.objects.filter(author=user).count(), 1)
        new_fb = Feedback.objects.get(author=user)
        self.assertEqual(new_fb.sentiment, 'Olumlu')
        self.assertIn('Samsun Üniversitesi', new_fb.ai_solution)

        # Normal üye kurum yönetim paneline erişememeli
        dash_resp = self.client.get(reverse('dashboard'))
        self.assertRedirects(dash_resp, reverse('student_form'))

    def test_manager_dashboard_reply_evaluation_and_tenant_isolation(self):
        fb_a = Feedback.objects.create(
            institution=self.inst_a,
            category='İnternet',
            text='B blokta wifi çalışmıyor.',
            sentiment='Olumsuz',
            score=90.0,
            student_email='ogr1@samsun.edu.tr',
        )
        fb_b = Feedback.objects.create(
            institution=self.inst_b,
            category='İnternet',
            text='Diğer kurum şikayeti.',
            sentiment='Olumsuz',
            score=90.0,
        )

        self.client.login(username='samuadmin', password='Password123!')

        dash_resp = self.client.get(reverse('dashboard'))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, fb_a.tracking_code)
        self.assertNotContains(dash_resp, fb_b.tracking_code)

        # Yönetici kendi kurumunun şikayetini yanıtladığında AI yanıt değerlendirmesi ve çözüldü maili çalışmalı
        upd_resp = self.client.post(reverse('update_status', args=[fb_a.id]), {
            'status': 'Çözüldü',
            'admin_note': 'Bilgi İşlem ekibimiz B bloktaki erişim noktalarını kontrol etti, arıza giderildi ve hız testi yapıldı.',
        })
        self.assertRedirects(upd_resp, reverse('dashboard'))
        fb_a.refresh_from_db()
        self.assertEqual(fb_a.status, 'Çözüldü')
        self.assertIsNotNone(fb_a.admin_reply_accuracy_true)
        self.assertAlmostEqual(fb_a.admin_reply_accuracy_true + fb_a.admin_reply_accuracy_false, 100.0, places=1)
        self.assertEqual(len(mail.outbox), 1)

        # Yönetici başka kurumun kaydını güncelleyememeli (404)
        other_resp = self.client.post(reverse('update_status', args=[fb_b.id]), {
            'status': 'Çözüldü',
            'admin_note': 'Yetkisiz deneme',
        })
        self.assertEqual(other_resp.status_code, 404)

    def test_api_analyze_returns_extended_fields(self):
        resp = self.client.post(
            reverse('api_analyze'),
            {
                'text': 'Yemekler çok lezzetli ve temizdi, personel çok ilgiliydi.',
                'category': 'Yemekhane',
                'institution': 'Samsun Üniversitesi',
            },
            content_type='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['karar'], 'Olumlu')
        self.assertIn('dogruluk_yuzdesi', data)
        self.assertIn('yanlis_payi_yuzdesi', data)
        self.assertIn('tutarlilik_skoru', data)
        self.assertIn('cozum_onerisi', data)
        self.assertAlmostEqual(data['dogruluk_yuzdesi'] + data['yanlis_payi_yuzdesi'], 100.0, places=1)
