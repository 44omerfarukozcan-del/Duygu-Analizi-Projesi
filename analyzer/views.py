import csv
import json
import re

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db.models import Avg, Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .ai_service import (
    analyze_feedback_advanced,
    analyze_short_comment,
    evaluate_admin_reply,
)
from .email_service import (
    create_and_send_verification_code,
    send_feedback_resolved_email,
    validate_email_domain,
    verify_code,
)
from .models import (
    EmailVerificationCode,
    Feedback,
    FeedbackComment,
    Institution,
    UserProfile,
)

CATEGORIES = [
    'Yemekhane',
    'Kütüphane',
    'İnternet',
    'Ders Programı',
    'Ulaşım',
    'Temizlik',
    'Akademik / İdari',
    'Güvenlik',
    'Diğer',
]


def _get_or_create_profile(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


def is_institution_manager(user):
    if not user or not user.is_authenticated:
        return False
    try:
        return user.profile.is_institution_admin
    except UserProfile.DoesNotExist:
        return False


def is_verified_member(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    try:
        profile = user.profile
        return profile.is_email_verified or profile.is_institution_admin
    except UserProfile.DoesNotExist:
        return False


def _create_feedback_with_ai(institution, category, text, email, author=None):
    analiz = analyze_feedback_advanced(
        text=text,
        category=category,
        institution_name=institution.name,
    )
    return Feedback.objects.create(
        institution=institution,
        author=author,
        category=category,
        text=text,
        sentiment=analiz['sentiment'],
        score=analiz['score'],
        student_email=email,
        is_verified_submission=True,
        is_public=True,
        ai_summary=analiz['summary'],
        ai_solution=analiz['solution'],
        ai_accuracy_true=analiz['accuracy_true'],
        ai_accuracy_false=analiz['accuracy_false'],
        ai_consistency_score=analiz['consistency_score'],
        ai_consistency_note=analiz['consistency_note'],
        ai_urgency=analiz['urgency'],
        ai_engine=analiz['engine'],
    )


def _build_institution_feed_context(selected_institution, sentiment_filter='', search_query=''):
    base_qs = (
        Feedback.objects.filter(institution=selected_institution, is_public=True)
        .select_related('institution', 'author')
        .prefetch_related('comments__user')
        .order_by('-created_at')
    )

    total_count = base_qs.count()
    pos_count = base_qs.filter(sentiment='Olumlu').count()
    neg_count = base_qs.filter(sentiment='Olumsuz').count()
    neu_count = base_qs.filter(sentiment='Nötr').count()
    solved_count = base_qs.filter(status='Çözüldü').count()
    solved_rate = round((solved_count / total_count) * 100, 1) if total_count else 0.0

    filtered_qs = base_qs
    if sentiment_filter in ('Olumlu', 'Olumsuz', 'Nötr'):
        filtered_qs = filtered_qs.filter(sentiment=sentiment_filter)
    elif sentiment_filter == 'Cozuldu':
        filtered_qs = filtered_qs.filter(status='Çözüldü')

    if search_query:
        filtered_qs = filtered_qs.filter(
            Q(text__icontains=search_query)
            | Q(category__icontains=search_query)
            | Q(tracking_code__icontains=search_query)
        )

    return {
        'selected_institution': selected_institution,
        'feed_feedbacks': filtered_qs,
        'feed_stats': {
            'total': total_count,
            'pos': pos_count,
            'neg': neg_count,
            'neu': neu_count,
            'solved': solved_count,
            'solved_rate': solved_rate,
        },
        'sentiment_filter': sentiment_filter,
        'search_query': search_query,
    }


def _get_annotated_institutions():
    return Institution.objects.filter(is_active=True).annotate(
        total_feedbacks=Count('feedback', filter=Q(feedback__is_public=True)),
        pos_feedbacks=Count('feedback', filter=Q(feedback__is_public=True, feedback__sentiment='Olumlu')),
        neg_feedbacks=Count('feedback', filter=Q(feedback__is_public=True, feedback__sentiment='Olumsuz')),
        solved_feedbacks=Count('feedback', filter=Q(feedback__is_public=True, feedback__status='Çözüldü')),
    ).order_by('name')


def student_form(request):
    """
    Ana Sayfa:
    1) Üyeliksiz, yalnızca e-posta doğrulama kodu (OTP) ile hızlı şikayet/geri bildirim gönderme.
    2) Kurum seçilince Şikayetvar tarzı o kuruma özel olumlu/olumsuz yorum akışı.
    """
    kurumlar = _get_annotated_institutions()
    gonderildi = False
    yeni_kayit = None
    hata_mesaji = None
    form_data = {
        'institution': request.POST.get('institution', request.GET.get('kurum', '')),
        'category': request.POST.get('category', ''),
        'email': request.POST.get('email', '').strip(),
        'text': request.POST.get('text', '').strip(),
        'verification_code': request.POST.get('verification_code', '').strip(),
    }

    if request.method == 'POST':
        kurum_id = form_data['institution']
        category = form_data['category']
        text = form_data['text']
        email = form_data['email'].lower()
        code = form_data['verification_code']

        ok_domain, domain_err = validate_email_domain(email)
        if not ok_domain:
            hata_mesaji = domain_err
        elif not kurum_id or not category or not text:
            hata_mesaji = "Lütfen kurum, kategori ve açıklama alanlarının tamamını doldurun."
        elif len(text) < 5:
            hata_mesaji = "Lütfen şikayet veya önerinizi en az 5 karakter olacak şekilde yazın."
        elif not code:
            hata_mesaji = "Lütfen önce e-posta adresinize doğrulama kodu isteyip 6 haneli kodu girin."
        else:
            ok_code, code_err, _ = verify_code(
                email=email,
                code=code,
                purpose=EmailVerificationCode.PURPOSE_QUICK_FEEDBACK,
            )
            if not ok_code:
                hata_mesaji = code_err
            else:
                secilen_kurum = Institution.objects.filter(id=kurum_id, is_active=True).first()
                if not secilen_kurum:
                    hata_mesaji = "Geçerli bir kurum seçilmedi."
                else:
                    yeni_kayit = _create_feedback_with_ai(
                        institution=secilen_kurum,
                        category=category,
                        text=text,
                        email=email,
                        author=request.user if is_verified_member(request.user) else None,
                    )
                    gonderildi = True

    selected_institution = None
    kurum_param = request.GET.get('kurum')
    if yeni_kayit:
        selected_institution = yeni_kayit.institution
    elif kurum_param and kurum_param.isdigit():
        selected_institution = Institution.objects.filter(id=int(kurum_param), is_active=True).first()

    context = {
        'kurumlar': kurumlar,
        'categories': CATEGORIES,
        'gonderildi': gonderildi,
        'yeni_kayit': yeni_kayit,
        'takip_kodu': yeni_kayit.tracking_code if yeni_kayit else None,
        'hata_mesaji': hata_mesaji,
        'form_data': form_data,
        'is_member_verified': is_verified_member(request.user),
        'is_manager': is_institution_manager(request.user),
        'selected_institution': None,
    }

    if selected_institution:
        sentiment_filter = request.GET.get('duygu', '').strip()
        search_query = request.GET.get('q', '').strip()
        context.update(_build_institution_feed_context(selected_institution, sentiment_filter, search_query))

    return render(request, 'analyzer/student_form.html', context)


def institution_feed(request, institution_id):
    """Şikayetvar tarzı kuruma özel herkese açık geri bildirim ve yorum akışı."""
    selected_institution = get_object_or_404(Institution, id=institution_id, is_active=True)
    sentiment_filter = request.GET.get('duygu', '').strip()
    search_query = request.GET.get('q', '').strip()

    context = {
        'kurumlar': _get_annotated_institutions(),
        'categories': CATEGORIES,
        'is_member_verified': is_verified_member(request.user),
        'is_manager': is_institution_manager(request.user),
    }
    context.update(_build_institution_feed_context(selected_institution, sentiment_filter, search_query))
    return render(request, 'analyzer/institution_feed.html', context)


@require_POST
def send_feedback_code(request):
    """Üyeliksiz hızlı şikayet formu için Gmail SMTP üzerinden 6 haneli doğrulama kodu gönderir."""
    email = ''
    if request.content_type and 'application/json' in request.content_type:
        try:
            body = json.loads(request.body.decode('utf-8'))
            email = str(body.get('email', '')).strip().lower()
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'ok': False, 'message': 'Geçersiz istek formatı.'}, status=400)
    else:
        email = request.POST.get('email', '').strip().lower()

    ok, msg, _ = create_and_send_verification_code(
        email=email,
        purpose=EmailVerificationCode.PURPOSE_QUICK_FEEDBACK,
    )
    return JsonResponse({'ok': ok, 'message': msg}, status=200 if ok else 400)


@require_POST
def create_member_feedback(request, institution_id):
    """
    Şikayetvar tarzı kurum akışından gönderi/yorum yazma:
    Yalnızca e-posta doğrulamalı üye hesabı ile oturum açmış kullanıcılar kullanabilir.
    """
    institution = get_object_or_404(Institution, id=institution_id, is_active=True)
    feed_url = reverse('institution_feed', args=[institution.id])

    if not request.user.is_authenticated:
        messages.warning(request, "Kurum akışında gönderi paylaşmak için e-posta doğrulamalı üye girişi yapmalısınız.")
        return redirect(f"{reverse('member_login')}?next={feed_url}")

    if not is_verified_member(request.user):
        messages.warning(request, "Gönderi paylaşabilmek için önce e-posta adresinizi doğrulamanız gerekiyor.")
        request.session['pending_verify_email'] = request.user.email
        return redirect('member_verify_email')

    category = request.POST.get('category', '').strip()
    text = request.POST.get('text', '').strip()

    if not category or len(text) < 5:
        messages.error(request, "Lütfen kategori seçin ve en az 5 karakterlik bir geri bildirim yazın.")
        return redirect(feed_url)

    yeni_kayit = _create_feedback_with_ai(
        institution=institution,
        category=category,
        text=text,
        email=request.user.email or '',
        author=request.user,
    )
    messages.success(
        request,
        f"Gönderiniz yapay zeka tarafından '{yeni_kayit.sentiment}' (%{yeni_kayit.effective_accuracy_true} Doğru / %{yeni_kayit.effective_accuracy_false} Yanlış payı) olarak analiz edildi ve yayınlandı! Takip kodunuz: {yeni_kayit.tracking_code}",
    )
    return redirect(f"{feed_url}#feedback-{yeni_kayit.id}")


@require_POST
def add_comment(request, pk):
    """
    Şikayetvar tarzı kurum akışındaki bir gönderiye yorum yapma:
    Yalnızca e-posta doğrulamalı üye hesabı ile oturum açmış kullanıcılar yorum yazabilir.
    """
    feedback = get_object_or_404(Feedback, id=pk, is_public=True)
    next_url = request.POST.get('next') or reverse('institution_feed', args=[feedback.institution_id])

    if not request.user.is_authenticated:
        messages.warning(request, "Yorum yapabilmek için e-posta doğrulamalı üyelik ile giriş yapmalısınız.")
        return redirect(f"{reverse('member_login')}?next={next_url}")

    if not is_verified_member(request.user):
        messages.warning(request, "Yorum yapabilmek için e-posta adresinizi doğrulamanız gerekiyor.")
        request.session['pending_verify_email'] = request.user.email
        return redirect('member_verify_email')

    comment_text = request.POST.get('comment_text', '').strip()
    if len(comment_text) < 2:
        messages.error(request, "Yorum metni en az 2 karakter olmalıdır.")
        return redirect(f"{next_url}#feedback-{feedback.id}")

    comment_ai = analyze_short_comment(comment_text)
    FeedbackComment.objects.create(
        feedback=feedback,
        user=request.user,
        text=comment_text,
        sentiment=comment_ai['sentiment'],
        ai_accuracy_true=comment_ai['accuracy_true'],
        ai_accuracy_false=comment_ai['accuracy_false'],
    )
    messages.success(request, "Yorumunuz eklendi.")
    return redirect(f"{next_url}#feedback-{feedback.id}")


def member_register(request):
    """Şikayetvar topluluk akışı için e-posta doğrulamalı üye kayıt sayfası."""
    if request.user.is_authenticated and is_verified_member(request.user):
        return redirect('student_form')

    form_data = {
        'username': request.POST.get('username', '').strip(),
        'email': request.POST.get('email', '').strip().lower(),
    }
    error = None

    if request.method == 'POST':
        username = form_data['username']
        email = form_data['email']
        password = request.POST.get('password', '')
        password2 = request.POST.get('password2', '')

        ok_domain, domain_err = validate_email_domain(email)
        if not username or len(username) < 3 or not re.match(r'^[a-zA-Z0-9_.-]+$', username):
            error = "Kullanıcı adı en az 3 karakter olmalı ve yalnızca harf, rakam, _, ., - içermelidir."
        elif not ok_domain:
            error = domain_err
        elif len(password) < 6:
            error = "Şifre en az 6 karakter olmalıdır."
        elif password != password2:
            error = "Girilen şifreler birbiriyle eşleşmiyor."
        else:
            existing_email_user = User.objects.filter(email__iexact=email).first()
            if existing_email_user and existing_email_user.is_active:
                error = "Bu e-posta adresi ile zaten doğrulanmış bir hesap bulunuyor. Giriş yapabilirsiniz."
            elif User.objects.filter(username__iexact=username).exclude(
                id=existing_email_user.id if existing_email_user else None
            ).exists():
                error = "Bu kullanıcı adı zaten alınmış. Lütfen başka bir kullanıcı adı seçin."
            else:
                if existing_email_user and not existing_email_user.is_active:
                    user = existing_email_user
                    user.username = username
                    user.email = email
                    user.set_password(password)
                    user.save()
                else:
                    user = User.objects.create_user(
                        username=username,
                        email=email,
                        password=password,
                        is_active=False,
                    )
                profile = _get_or_create_profile(user)
                profile.is_email_verified = False
                profile.save(update_fields=['is_email_verified'])

                ok_mail, mail_msg, _ = create_and_send_verification_code(
                    email=email,
                    purpose=EmailVerificationCode.PURPOSE_REGISTER,
                    user=user,
                    cooldown_seconds=10,
                )
                if not ok_mail:
                    error = mail_msg
                else:
                    request.session['pending_verify_email'] = email
                    messages.info(request, mail_msg)
                    return redirect('member_verify_email')

    return render(request, 'analyzer/member_register.html', {
        'error': error,
        'form_data': form_data,
    })


def member_verify_email(request):
    """Üyelik kaydı sonrası e-postaya gelen 6 haneli kod ile hesap aktivasyonu."""
    email = request.POST.get('email', request.session.get('pending_verify_email', '')).strip().lower()
    error = None
    info_msg = None

    if request.method == 'POST':
        action = request.POST.get('action', 'verify')
        if action == 'resend':
            user = User.objects.filter(email__iexact=email).first()
            if not user:
                error = "Bu e-posta adresi ile kayıtlı hesap bulunamadı."
            else:
                ok_mail, mail_msg, _ = create_and_send_verification_code(
                    email=email,
                    purpose=EmailVerificationCode.PURPOSE_REGISTER,
                    user=user,
                )
                if ok_mail:
                    request.session['pending_verify_email'] = email
                    info_msg = mail_msg
                else:
                    error = mail_msg
        else:
            code = request.POST.get('code', '').strip()
            ok_code, code_msg, record = verify_code(
                email=email,
                code=code,
                purpose=EmailVerificationCode.PURPOSE_REGISTER,
            )
            if not ok_code:
                error = code_msg
            else:
                user = (record.user if record and record.user else None) or User.objects.filter(email__iexact=email).first()
                if not user:
                    error = "Doğrulanacak kullanıcı hesabı bulunamadı."
                else:
                    user.is_active = True
                    user.save(update_fields=['is_active'])
                    profile = _get_or_create_profile(user)
                    profile.is_email_verified = True
                    profile.save(update_fields=['is_email_verified'])
                    request.session.pop('pending_verify_email', None)
                    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                    messages.success(request, f"Hoş geldiniz @{user.username}! E-posta adresiniz doğrulandı, artık kurum akışlarında gönderi ve yorum yazabilirsiniz.")
                    return redirect('student_form')

    return render(request, 'analyzer/member_verify.html', {
        'email': email,
        'error': error,
        'info_msg': info_msg,
    })


def member_login(request):
    """Şikayetvar topluluğu üye girişi (kullanıcı adı veya e-posta ile)."""
    next_url = request.GET.get('next') or request.POST.get('next') or ''
    if request.user.is_authenticated and is_verified_member(request.user):
        return redirect(next_url or 'student_form')

    error = None
    identifier = request.POST.get('identifier', '').strip()

    if request.method == 'POST':
        password = request.POST.get('password', '')
        target_user = None
        if '@' in identifier:
            target_user = User.objects.filter(email__iexact=identifier).first()
        else:
            target_user = User.objects.filter(username__iexact=identifier).first()

        if not target_user or not target_user.check_password(password):
            error = "Kullanıcı adı/e-posta veya şifre hatalı."
        elif not target_user.is_active or (not is_verified_member(target_user)):
            request.session['pending_verify_email'] = target_user.email
            messages.warning(request, "Hesabınız henüz e-posta doğrulamasından geçmemiş. Lütfen doğrulama kodunu girin veya yeni kod isteyin.")
            return redirect('member_verify_email')
        else:
            user = authenticate(request, username=target_user.username, password=password)
            if user is not None:
                login(request, user)
                if next_url:
                    return redirect(next_url)
                if is_institution_manager(user):
                    return redirect('dashboard')
                return redirect('student_form')
            error = "Oturum açılamadı. Lütfen tekrar deneyin."

    return render(request, 'analyzer/member_login.html', {
        'error': error,
        'identifier': identifier,
        'next': next_url,
    })


@require_POST
def member_logout(request):
    logout(request)
    messages.info(request, "Oturumunuz kapatıldı.")
    return redirect('student_form')


def track_status(request):
    feedback = None
    error = None
    code = ''

    if request.method == 'POST':
        code = request.POST.get('tracking_code', '').strip().upper()
    elif request.GET.get('kod'):
        code = request.GET.get('kod', '').strip().upper()

    if code:
        try:
            feedback = Feedback.objects.select_related('institution', 'author').get(tracking_code=code)
        except Feedback.DoesNotExist:
            error = "Bu takip numarasına ait bir kayıt bulunamadı."

    return render(request, 'analyzer/track_status.html', {
        'feedback': feedback,
        'error': error,
        'code': code,
        'is_member_verified': is_verified_member(request.user),
        'is_manager': is_institution_manager(request.user),
    })


@login_required(login_url='/login/')
def dashboard(request):
    if not is_institution_manager(request.user) and not request.user.is_superuser:
        messages.info(request, "Yönetim paneli yalnızca kurum yöneticileri içindir.")
        return redirect('student_form')

    if is_institution_manager(request.user):
        kullanici_kurumu = request.user.profile.institution
        feedbacks = Feedback.objects.filter(institution=kullanici_kurumu).select_related('institution', 'author').order_by('-created_at')
        kurum_adi = kullanici_kurumu.name
    else:
        feedbacks = Feedback.objects.all().select_related('institution', 'author').order_by('-created_at')
        kurum_adi = "Tüm Kurumlar (Süper Yönetici)"

    total_count = feedbacks.count()
    category_data = feedbacks.values('category').annotate(count=Count('category')).order_by('-count')
    avg_accuracy = feedbacks.aggregate(avg=Avg('ai_accuracy_true'))['avg'] or 0.0
    avg_consistency = feedbacks.aggregate(avg=Avg('ai_consistency_score'))['avg'] or 0.0

    context = {
        'feedbacks': feedbacks,
        'total': total_count,
        'pos_count': feedbacks.filter(sentiment='Olumlu').count(),
        'neg_count': feedbacks.filter(sentiment='Olumsuz').count(),
        'neu_count': feedbacks.filter(sentiment='Nötr').count(),
        'avg_accuracy': round(avg_accuracy, 1),
        'avg_consistency': round(avg_consistency, 1),
        'category_data': category_data,
        'kurum_adi': kurum_adi,
    }
    return render(request, 'analyzer/dashboard.html', context)


@login_required(login_url='/login/')
@require_POST
def update_status(request, pk):
    if not is_institution_manager(request.user) and not request.user.is_superuser:
        messages.error(request, "Bu işlem için yetkiniz yok.")
        return redirect('student_form')

    if is_institution_manager(request.user):
        feedback = get_object_or_404(Feedback, id=pk, institution=request.user.profile.institution)
    else:
        feedback = get_object_or_404(Feedback, id=pk)

    feedback.status = request.POST.get('status', 'Beklemede')
    feedback.admin_note = request.POST.get('admin_note', '').strip()

    # Yönetici yanıtı yazıldıysa AI ile yanıt yeterlilik/doğruluk değerlendirmesi yap
    if feedback.admin_note:
        reply_eval = evaluate_admin_reply(
            feedback_text=feedback.text,
            category=feedback.category,
            institution_name=feedback.institution.name,
            admin_note=feedback.admin_note,
            status=feedback.status,
        )
        feedback.admin_reply_accuracy_true = reply_eval['accuracy_true']
        feedback.admin_reply_accuracy_false = reply_eval['accuracy_false']
        feedback.admin_reply_evaluation = reply_eval['evaluation']

    feedback.save()

    if feedback.status == 'Çözüldü' and feedback.student_email:
        send_feedback_resolved_email(feedback)

    messages.success(request, f"{feedback.tracking_code} numaralı bildirim güncellendi.")
    return redirect('dashboard')


@login_required(login_url='/login/')
@require_POST
def reanalyze_feedback(request, pk):
    """Eski veya mevcut bir geri bildirimi gelişmiş hibrit yapay zeka ile yeniden analiz eder."""
    if not is_institution_manager(request.user) and not request.user.is_superuser:
        return redirect('student_form')

    if is_institution_manager(request.user):
        feedback = get_object_or_404(Feedback, id=pk, institution=request.user.profile.institution)
    else:
        feedback = get_object_or_404(Feedback, id=pk)

    analiz = analyze_feedback_advanced(
        text=feedback.text,
        category=feedback.category,
        institution_name=feedback.institution.name,
    )
    feedback.sentiment = analiz['sentiment']
    feedback.score = analiz['score']
    feedback.ai_summary = analiz['summary']
    feedback.ai_solution = analiz['solution']
    feedback.ai_accuracy_true = analiz['accuracy_true']
    feedback.ai_accuracy_false = analiz['accuracy_false']
    feedback.ai_consistency_score = analiz['consistency_score']
    feedback.ai_consistency_note = analiz['consistency_note']
    feedback.ai_urgency = analiz['urgency']
    feedback.ai_engine = analiz['engine']
    feedback.save()

    messages.success(request, f"{feedback.tracking_code} gelişmiş yapay zeka ile yeniden analiz edildi.")
    return redirect('dashboard')


@login_required(login_url='/login/')
def export_to_excel(request):
    if not is_institution_manager(request.user) and not request.user.is_superuser:
        return redirect('student_form')

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="sistem_analiz_raporu.csv"'
    response.write(u'\ufeff'.encode('utf8'))
    writer = csv.writer(response, delimiter=';')
    writer.writerow([
        'Tarih', 'Kurum', 'Takip Kodu', 'Durum', 'Kategori', 'Geri Bildirim',
        'Karar', 'Skor', 'AI Doğruluk (%)', 'AI Yanılma (%)',
        'Tutarlılık (%)', 'Aciliyet', 'Kuruma AI Çözüm Önerisi',
    ])

    if is_institution_manager(request.user):
        feedbacks = Feedback.objects.filter(institution=request.user.profile.institution).order_by('-created_at')
    else:
        feedbacks = Feedback.objects.all().order_by('-created_at')

    for f in feedbacks:
        tarih = f.created_at.strftime("%Y-%m-%d %H:%M")
        writer.writerow([
            tarih, f.institution.name, f.tracking_code, f.status, f.category, f.text,
            f.sentiment, f.score, f.effective_accuracy_true, f.effective_accuracy_false,
            f.ai_consistency_score, f.ai_urgency, (f.ai_solution or '').replace('\n', ' | '),
        ])
    return response


@api_view(['POST'])
def api_analyze(request):
    text = str(request.data.get('text', '')).strip()
    if not text:
        return Response({'hata': 'Metin gönderin.'}, status=400)
    category = str(request.data.get('category', 'Genel')).strip() or 'Genel'
    institution_name = str(request.data.get('institution', 'Kurum')).strip() or 'Kurum'

    analiz = analyze_feedback_advanced(text=text, category=category, institution_name=institution_name)
    return Response({
        'metin': text,
        'karar': analiz['sentiment'],
        'skor': analiz['score'],
        'dogruluk_yuzdesi': analiz['accuracy_true'],
        'yanlis_payi_yuzdesi': analiz['accuracy_false'],
        'tutarlilik_skoru': analiz['consistency_score'],
        'tutarlilik_notu': analiz['consistency_note'],
        'aciliyet': analiz['urgency'],
        'degerlendirme': analiz['summary'],
        'cozum_onerisi': analiz['solution'],
        'motor': analiz['engine'],
    })
