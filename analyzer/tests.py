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
        self.assertIn('kisisel_bilgi_iceriyor', data)
        self.assertAlmostEqual(data['dogruluk_yuzdesi'] + data['yanlis_payi_yuzdesi'], 100.0, places=1)

    def test_kvkk_pii_auto_hides_feedback_and_blocks_pii_comments(self):
        # Telefon ve T.C. içeren şikayet otomatik olarak is_public=False olmalı
        self.client.post(reverse('send_feedback_code'), {'email': 'kvkktest@samsun.edu.tr'})
        code_obj = EmailVerificationCode.objects.get(
            email='kvkktest@samsun.edu.tr',
            purpose=EmailVerificationCode.PURPOSE_QUICK_FEEDBACK,
        )
        self.client.post(reverse('student_form'), {
            'institution': self.inst_a.id,
            'category': 'Akademik / İdari',
            'email': 'kvkktest@samsun.edu.tr',
            'verification_code': code_obj.code,
            'text': 'Benim telefonum 0532 123 45 67 ve TC 12345678901, kaydım silinmiş lütfen arayın.',
        })
        fb = Feedback.objects.get(student_email='kvkktest@samsun.edu.tr')
        self.assertTrue(fb.contains_personal_info)
        self.assertFalse(fb.is_public)

        # Herkese açık kurum akışında GÖRÜNMEMELİ
        feed_resp = self.client.get(reverse('institution_feed', args=[self.inst_a.id]))
        self.assertNotContains(feed_resp, '0532 123 45 67')
        self.assertNotContains(feed_resp, fb.tracking_code)

        # Takip koduyla /takip/ sayfasında ve kurum yöneticisinin /dashboard/ panelinde GÖRÜNMELİ
        track_resp = self.client.get(reverse('track_status'), {'kod': fb.tracking_code})
        self.assertContains(track_resp, fb.tracking_code)
        self.assertContains(track_resp, 'Gizli Bildirim')

        self.client.login(username='samuadmin', password='Password123!')
        dash_resp = self.client.get(reverse('dashboard'))
        self.assertContains(dash_resp, fb.tracking_code)
        self.assertContains(dash_resp, 'KVKK Gizli')

        # Yorumlarda da telefon numarası engellenmeli
        pub_fb = Feedback.objects.create(
            institution=self.inst_a,
            category='İnternet',
            text='Kampüs wifi yavaş.',
            sentiment='Olumsuz',
            score=85.0,
            is_public=True,
        )
        self.client.post(reverse('add_comment', args=[pub_fb.id]), {
            'comment_text': 'Beni 0555 444 33 22 numarasından arayın.',
        })
        self.assertEqual(FeedbackComment.objects.count(), 0)

    def test_open_website_complaint_and_verified_institution_blue_tick_claim(self):
        # 1. Kayıtlı olmayan herhangi bir web sitesi / marka için üyeliksiz OTP ile şikayet yazılabilmeli
        self.client.post(reverse('send_feedback_code'), {'email': 'musteri@samsun.edu.tr'})
        code_obj = EmailVerificationCode.objects.get(
            email='musteri@samsun.edu.tr',
            purpose=EmailVerificationCode.PURPOSE_QUICK_FEEDBACK,
        )
        resp = self.client.post(reverse('student_form'), {
            'institution': '__custom__',
            'custom_institution_name': 'Örnek Kargo',
            'custom_website_url': 'https://www.ornekkargo.com/takip',
            'category': 'Kargo / Teslimat',
            'email': 'musteri@samsun.edu.tr',
            'verification_code': code_obj.code,
            'text': 'Kargom 5 gündür şubede bekliyor, teslimat çok yavaş.',
        })
        self.assertEqual(resp.status_code, 200)
        new_inst = Institution.objects.get(domain='ornekkargo.com')
        self.assertEqual(new_inst.name, 'Örnek Kargo')
        self.assertFalse(new_inst.is_verified)
        self.assertTrue(new_inst.created_by_community)
        fb = Feedback.objects.get(institution=new_inst)
        self.assertEqual(fb.target_url, 'https://www.ornekkargo.com/takip')

        # 2. Kurum üyeliğinde Gmail veya başka alan adı RED edilmeli
        bad_gmail = self.client.post(reverse('institution_register'), {
            'institution_name': 'Örnek Kargo',
            'website_url': 'https://ornekkargo.com',
            'official_email': 'sahte@gmail.com',
            'username': 'kargo_admin',
            'password': 'CorpPassword123',
            'password2': 'CorpPassword123',
        })
        self.assertEqual(bad_gmail.status_code, 200)
        self.assertFalse(User.objects.filter(username='kargo_admin').exists())

        bad_domain = self.client.post(reverse('institution_register'), {
            'institution_name': 'Örnek Kargo',
            'website_url': 'https://ornekkargo.com',
            'official_email': 'info@baskasite.com',
            'username': 'kargo_admin',
            'password': 'CorpPassword123',
            'password2': 'CorpPassword123',
        })
        self.assertEqual(bad_domain.status_code, 200)
        self.assertFalse(User.objects.filter(username='kargo_admin').exists())

        # 3. Resmi alan adı e-postasıyla kayıt + 6 haneli doğrulama -> Mavi Tik + mevcut şikayetleri devralma
        mail.outbox.clear()
        ok_reg = self.client.post(reverse('institution_register'), {
            'institution_name': 'Örnek Kargo A.Ş.',
            'website_url': 'https://ornekkargo.com',
            'official_email': 'destek@ornekkargo.com',
            'username': 'kargo_yetkili',
            'password': 'CorpPassword123',
            'password2': 'CorpPassword123',
        })
        self.assertRedirects(ok_reg, reverse('institution_verify'))
        self.assertEqual(len(mail.outbox), 1)

        inst_code = EmailVerificationCode.objects.get(
            email='destek@ornekkargo.com',
            purpose=EmailVerificationCode.PURPOSE_INSTITUTION,
        )
        ver_resp = self.client.post(reverse('institution_verify'), {
            'action': 'verify',
            'email': 'destek@ornekkargo.com',
            'code': inst_code.code,
        })
        self.assertRedirects(ver_resp, reverse('dashboard'))

        new_inst.refresh_from_db()
        self.assertTrue(new_inst.is_verified)
        self.assertEqual(new_inst.official_email, 'destek@ornekkargo.com')

        # 4. Doğrulanmış kurum yetkilisi önceden yazılan şikayete Mavi Tikli resmi yanıt verebilmeli
        self.client.post(reverse('update_status', args=[fb.id]), {
            'status': 'Çözüldü',
            'admin_note': 'Kargonuz bugün dağıtıma çıkarıldı ve teslim edildi. Yaşanan gecikme için özür dileriz.',
        })
        self.client.post(reverse('add_comment', args=[fb.id]), {
            'comment_text': 'Konuyla ilgili destek ekibimiz süreci yakından takip etmektedir.',
        })

        official_comment = FeedbackComment.objects.get(feedback=fb)
        self.assertTrue(official_comment.is_official_reply)

        feed_html = self.client.get(reverse('institution_feed', args=[new_inst.id]))
        self.assertContains(feed_html, 'Doğrulanmış Hesap')
        self.assertContains(feed_html, 'Kargonuz bugün dağıtıma çıkarıldı')

    def test_security_open_redirect_spam_filter_and_progress_bar_dot_locale(self):
        # 1. Open Redirect engellenmeli
        user = User.objects.create_user(username='secuser', email='sec@samsun.edu.tr', password='SecPassword1')
        UserProfile.objects.create(user=user, is_email_verified=True)
        resp = self.client.post(reverse('member_login'), {
            'identifier': 'secuser',
            'password': 'SecPassword1',
            'next': 'https://evil.example.com/phish',
        })
        self.assertRedirects(resp, reverse('student_form'))

        # 2. Spam/scam link ve anlamsız tuşlama engellenmeli
        spam_resp = self.client.post(reverse('create_member_feedback', args=[self.inst_a.id]), {
            'category': 'İnternet',
            'text': 'READ THE NEWS $50,000,000 PER MONTH https://telegra.ph/scam',
        })
        self.assertEqual(spam_resp.status_code, 302)
        self.assertEqual(Feedback.objects.filter(author=user).count(), 0)

        gib_resp = self.client.post(reverse('create_member_feedback', args=[self.inst_a.id]), {
            'category': 'İnternet',
            'text': 'Kfkwkdjej',
        })
        self.assertEqual(gib_resp.status_code, 302)
        self.assertEqual(Feedback.objects.filter(author=user).count(), 0)

        # 3. Türkçe yerel ayarda bile CSS progress bar genişliği nokta (.) ile üretilmeli (virgül değil!)
        fb = Feedback.objects.create(
            institution=self.inst_a,
            category='Yemekhane',
            text='Yemekhane bugün çok düzenli ve temizdi, teşekkürler.',
            sentiment='Olumlu',
            score=92.5,
            ai_accuracy_true=92.5,
            ai_accuracy_false=7.5,
            is_public=True,
        )
        html = self.client.get(reverse('institution_feed', args=[self.inst_a.id])).content.decode('utf-8')
        self.assertIn('width: 92.5%;', html)
        self.assertIn('width: 7.5%;', html)
        self.assertNotIn('width: 92,5%;', html)

        # 4. Çift tıklamayla 15 sn içinde aynı yorum 2 kez eklenmemeli
        self.client.post(reverse('add_comment', args=[fb.id]), {'comment_text': 'Ben de çok beğendim.'})
        self.client.post(reverse('add_comment', args=[fb.id]), {'comment_text': 'Ben de çok beğendim.'})
        self.assertEqual(FeedbackComment.objects.filter(feedback=fb).count(), 1)


