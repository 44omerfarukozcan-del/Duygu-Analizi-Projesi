import csv
import json
import re
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .ai_service import (
    analyze_feedback_advanced,
    analyze_short_comment,
    detect_personal_info_regex,
    detect_spam_or_gibberish,
    evaluate_admin_reply,
)
from .email_service import (
    create_and_send_verification_code,
    normalize_website_and_domain,
    send_feedback_resolved_email,
    validate_corporate_email,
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
    'Hizmet / Müşteri İlişkileri',
    'Web Sitesi / Uygulama',
    'Kargo / Teslimat',
    'Fiyat / Ödeme',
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


def _safe_next_url(request, raw_url: str, fallback: str) -> str:
    candidate = (raw_url or '').strip()
    if candidate and url_has_allowed_host_and_scheme(
        candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return fallback


def _get_client_ip(request) -> str:
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', 'unknown')


def _is_rate_limited(request, scope: str, limit: int, window_seconds: int) -> bool:
    ip = _get_client_ip(request)
    key = f"rl:{scope}:{ip}"
    count = cache.get(key, 0)
    if count >= limit:
        return True
    cache.set(key, count + 1, timeout=window_seconds)
    return False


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


def _resolve_or_create_institution(institution_id='', custom_name='', custom_url=''):
    """
    Kayıtlı kurum ID'si veya serbest girilen kurum adı / web sitesi URL'sinden
    ilgili Institution kaydını bulur ya da topluluk adına yeni bir kurum sayfası oluşturur.
    """
    clean_url, domain = normalize_website_and_domain(custom_url)
    clean_name = (custom_name or '').strip()

    if institution_id and str(institution_id).isdigit():
        inst = Institution.objects.filter(id=int(institution_id), is_active=True).first()
        if inst:
            return inst, clean_url

    if not clean_name and not domain:
        return None, ''

    inst = None
    if domain:
        inst = Institution.objects.filter(domain__iexact=domain).first()
    if not inst and clean_name:
        inst = Institution.objects.filter(name__iexact=clean_name).first()

    if inst:
        changed = False
        if domain and not inst.domain:
            inst.domain = domain
            changed = True
        if clean_url and not inst.website_url:
            inst.website_url = f"https://{domain}" if domain else clean_url
            changed = True
        if not inst.is_active:
            inst.is_active = True
            changed = True
        if changed:
            inst.save()
        return inst, clean_url

    display_name = clean_name or domain
    inst = Institution.objects.create(
        name=display_name[:200],
        website_url=f"https://{domain}" if domain else '',
        domain=domain[:255],
        is_active=True,
        is_verified=False,
        created_by_community=True,
    )
    return inst, clean_url


def _create_feedback_with_ai(
    institution,
    category,
    text,
    email,
    author=None,
    target_url='',
    user_requested_private=False,
):
    analiz = analyze_feedback_advanced(
        text=text,
        category=category,
        institution_name=institution.name,
    )
    has_pii = bool(analiz.get('contains_personal_info', False))
    privacy_reason = str(analiz.get('privacy_reason', '')).strip()[:295]

    if has_pii:
        is_public = False
        if not privacy_reason:
            privacy_reason = "KVKK Koruması: Kişisel veri tespit edildiği için herkese açık akıştan gizlendi."
    elif user_requested_private:
        is_public = False
        privacy_reason = "Kullanıcı tercihi: Sadece kurum yönetimine gizli olarak iletildi."
    else:
        is_public = True

    return Feedback.objects.create(
        institution=institution,
        author=author,
        category=category,
        text=text,
        sentiment=analiz['sentiment'],
        score=analiz['score'],
        student_email=email,
        is_verified_submission=True,
        is_public=is_public,
        contains_personal_info=has_pii,
        privacy_reason=privacy_reason,
        target_url=target_url[:400],
        ai_summary=analiz['summary'],
        ai_solution=analiz['solution'],
        ai_accuracy_true=analiz['accuracy_true'],
        ai_accuracy_false=analiz['accuracy_false'],
        ai_consistency_score=analiz['consistency_score'],
        ai_consistency_note=analiz['consistency_note'],
        ai_urgency=analiz['urgency'],
        ai_engine=analiz['engine'],
    )


def _build_institution_feed_context(
    selected_institution,
    sentiment_filter='',
    search_query='',
    current_user=None,
    page_number=1,
):
    all_inst_qs = Feedback.objects.filter(institution=selected_institution)
    hidden_count = all_inst_qs.filter(is_public=False).count()

    base_qs = (
        all_inst_qs.filter(is_public=True)
        .select_related('institution', 'author')
        .prefetch_related('comments__user__profile__institution')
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

    paginator = Paginator(filtered_qs, 10)
    page_obj = paginator.get_page(page_number)

    is_owner_manager = (
        is_institution_manager(current_user)
        and current_user.profile.institution_id == selected_institution.id
    )

    return {
        'selected_institution': selected_institution,
        'feed_feedbacks': page_obj,
        'page_obj': page_obj,
        'feed_stats': {
            'total': total_count,
            'pos': pos_count,
            'neg': neg_count,
            'neu': neu_count,
            'solved': solved_count,
            'solved_rate': solved_rate,
            'hidden': hidden_count,
        },
        'sentiment_filter': sentiment_filter,
        'search_query': search_query,
        'is_owner_manager': is_owner_manager,
    }


def _get_annotated_institutions(search_q=''):
    qs = Institution.objects.filter(is_active=True)
    if search_q:
        qs = qs.filter(Q(name__icontains=search_q) | Q(domain__icontains=search_q))
    return qs.annotate(
        total_feedbacks=Count('feedback', filter=Q(feedback__is_public=True)),
        pos_feedbacks=Count('feedback', filter=Q(feedback__is_public=True, feedback__sentiment='Olumlu')),
        neg_feedbacks=Count('feedback', filter=Q(feedback__is_public=True, feedback__sentiment='Olumsuz')),
        solved_feedbacks=Count('feedback', filter=Q(feedback__is_public=True, feedback__status='Çözüldü')),
    ).order_by('-is_verified', '-total_feedbacks', 'name')


def student_form(request):
    """
    Ana Sayfa:
    1) Tüm kurumları / markaları / web sitelerini arama ve Şikayetvar tarzı akışını görme.
    2) Üyeliksiz, yalnızca e-posta doğrulama koduyla KAYITLI veya SERBEST (herhangi bir kurum/web sitesi URL'si) şikayet yazma.
    3) KVKK / kişisel bilgi içeren bildirimleri otomatik gizleme.
    """
    kurum_ara = request.GET.get('kurum_ara', '').strip()
    kurumlar = _get_annotated_institutions(kurum_ara)
    all_institutions = _get_annotated_institutions()
    gonderildi = False
    yeni_kayit = None
    hata_mesaji = None

    form_data = {
        'institution': request.POST.get('institution', request.GET.get('kurum', '')),
        'custom_institution_name': request.POST.get('custom_institution_name', '').strip(),
        'custom_website_url': request.POST.get('custom_website_url', '').strip(),
        'category': request.POST.get('category', ''),
        'email': request.POST.get('email', '').strip(),
        'text': request.POST.get('text', '').strip(),
        'verification_code': request.POST.get('verification_code', '').strip(),
        'keep_private': request.POST.get('keep_private') == 'on',
    }

    if request.method == 'POST':
        kurum_id = form_data['institution']
        custom_name = form_data['custom_institution_name']
        custom_url = form_data['custom_website_url']
        category = form_data['category']
        text = form_data['text']
        email = form_data['email'].lower()
        code = form_data['verification_code']
        keep_private = form_data['keep_private']

        ok_domain, domain_err = validate_email_domain(email)
        if not ok_domain:
            hata_mesaji = domain_err
        elif (not kurum_id or kurum_id == '__custom__') and not custom_name and not custom_url:
            hata_mesaji = "Lütfen kayıtlı bir kurum seçin VEYA şikayet etmek istediğiniz kurum adını / web sitesi bağlantısını yazın."
        elif not category or not text:
            hata_mesaji = "Lütfen kategori ve açıklama alanlarını eksiksiz doldurun."
        elif len(text) > 3000:
            hata_mesaji = "Açıklama metni en fazla 3000 karakter olabilir."
        elif detect_spam_or_gibberish(text)[0]:
            hata_mesaji = detect_spam_or_gibberish(text)[1]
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
                secilen_kurum, target_url = _resolve_or_create_institution(
                    institution_id='' if kurum_id == '__custom__' else kurum_id,
                    custom_name=custom_name,
                    custom_url=custom_url,
                )
                if not secilen_kurum:
                    hata_mesaji = "Geçerli bir kurum adı veya web sitesi bağlantısı girilmedi (örn: https://ornekfirma.com)."
                else:
                    yeni_kayit = _create_feedback_with_ai(
                        institution=secilen_kurum,
                        category=category,
                        text=text,
                        email=email,
                        author=request.user if is_verified_member(request.user) else None,
                        target_url=target_url,
                        user_requested_private=keep_private,
                    )
                    gonderildi = True
                    kurumlar = _get_annotated_institutions(kurum_ara)
                    all_institutions = _get_annotated_institutions()

    selected_institution = None
    kurum_param = request.GET.get('kurum')
    if yeni_kayit:
        selected_institution = yeni_kayit.institution
    elif kurum_param and kurum_param.isdigit():
        selected_institution = Institution.objects.filter(id=int(kurum_param), is_active=True).first()

    context = {
        'kurumlar': kurumlar,
        'all_institutions': all_institutions,
        'kurum_ara': kurum_ara,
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
        page_number = request.GET.get('sayfa', 1)
        context.update(
            _build_institution_feed_context(
                selected_institution,
                sentiment_filter,
                search_query,
                current_user=request.user,
                page_number=page_number,
            )
        )

    return render(request, 'analyzer/student_form.html', context)


def institution_feed(request, institution_id):
    """Şikayetvar tarzı kuruma özel herkese açık geri bildirim ve yorum akışı (kişisel bilgi içerenler gizlenir)."""
    selected_institution = get_object_or_404(Institution, id=institution_id, is_active=True)
    sentiment_filter = request.GET.get('duygu', '').strip()
    search_query = request.GET.get('q', '').strip()
    page_number = request.GET.get('sayfa', 1)

    context = {
        'kurumlar': _get_annotated_institutions(),
        'categories': CATEGORIES,
        'is_member_verified': is_verified_member(request.user),
        'is_manager': is_institution_manager(request.user),
    }
    context.update(
        _build_institution_feed_context(
            selected_institution,
            sentiment_filter,
            search_query,
            current_user=request.user,
            page_number=page_number,
        )
    )
    return render(request, 'analyzer/institution_feed.html', context)


@require_POST
def send_feedback_code(request):
    """Üyeliksiz hızlı şikayet formu için e-posta üzerinden 6 haneli doğrulama kodu gönderir."""
    if _is_rate_limited(request, 'send_code', limit=12, window_seconds=600):
        return JsonResponse(
            {'ok': False, 'message': 'Çok fazla doğrulama kodu isteği gönderildi. Lütfen birkaç dakika sonra tekrar deneyin.'},
            status=429,
        )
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
def create_open_member_feedback(request):
    """
    Doğrulanmış üyelerin ana sayfadan istediği herhangi bir web sitesi bağlantısı
    veya kurum/marka adı hakkında doğrudan Şikayetvar tarzı gönderi paylaşması.
    """
    if not request.user.is_authenticated:
        messages.warning(request, "Topluluk gönderisi paylaşmak için e-posta doğrulamalı üye girişi yapmalısınız.")
        return redirect(f"{reverse('member_login')}?next={reverse('student_form')}")

    if not is_verified_member(request.user):
        messages.warning(request, "Gönderi paylaşabilmek için önce e-posta adresinizi doğrulamanız gerekiyor.")
        request.session['pending_verify_email'] = request.user.email
        return redirect('member_verify_email')

    kurum_id = request.POST.get('institution', '').strip()
    custom_name = request.POST.get('custom_institution_name', '').strip()
    custom_url = request.POST.get('custom_website_url', '').strip()
    category = request.POST.get('category', '').strip()
    text = request.POST.get('text', '').strip()
    keep_private = request.POST.get('keep_private') == 'on'

    if not category or not text:
        messages.error(request, "Lütfen kategori seçin ve geri bildirim metnini yazın.")
        return redirect('student_form')
    if len(text) > 3000:
        messages.error(request, "Geri bildirim metni en fazla 3000 karakter olabilir.")
        return redirect('student_form')
    is_spam, spam_err = detect_spam_or_gibberish(text)
    if is_spam:
        messages.error(request, spam_err)
        return redirect('student_form')

    secilen_kurum, target_url = _resolve_or_create_institution(
        institution_id='' if kurum_id == '__custom__' else kurum_id,
        custom_name=custom_name,
        custom_url=custom_url,
    )
    if not secilen_kurum:
        messages.error(request, "Lütfen kayıtlı bir kurum seçin veya geçerli bir kurum adı / web sitesi adresi yazın.")
        return redirect('student_form')

    yeni_kayit = _create_feedback_with_ai(
        institution=secilen_kurum,
        category=category,
        text=text,
        email=request.user.email or '',
        author=request.user,
        target_url=target_url,
        user_requested_private=keep_private,
    )

    if not yeni_kayit.is_public:
        messages.warning(
            request,
            f"Bildiriminiz alındı (Takip Kodu: {yeni_kayit.tracking_code}). {yeni_kayit.privacy_reason} Bu nedenle herkese açık akışta gösterilmiyor; takip kodunuzla izleyebilirsiniz.",
        )
        return redirect(f"{reverse('track_status')}?kod={yeni_kayit.tracking_code}")

    messages.success(
        request,
        f"Gönderiniz '{yeni_kayit.sentiment}' (%{yeni_kayit.effective_accuracy_true} Doğru / %{yeni_kayit.effective_accuracy_false} Yanlış payı) olarak analiz edildi ve {secilen_kurum.name} sayfasında yayınlandı! Takip kodunuz: {yeni_kayit.tracking_code}",
    )
    return redirect(f"{reverse('institution_feed', args=[secilen_kurum.id])}#feedback-{yeni_kayit.id}")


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
    keep_private = request.POST.get('keep_private') == 'on'

    if not category or not text:
        messages.error(request, "Lütfen kategori seçin ve geri bildirim metnini yazın.")
        return redirect(feed_url)
    if len(text) > 3000:
        messages.error(request, "Geri bildirim metni en fazla 3000 karakter olabilir.")
        return redirect(feed_url)
    is_spam, spam_err = detect_spam_or_gibberish(text)
    if is_spam:
        messages.error(request, spam_err)
        return redirect(feed_url)

    yeni_kayit = _create_feedback_with_ai(
        institution=institution,
        category=category,
        text=text,
        email=request.user.email or '',
        author=request.user,
        target_url=institution.website_url or '',
        user_requested_private=keep_private,
    )

    if not yeni_kayit.is_public:
        messages.warning(
            request,
            f"Bildiriminiz alındı (Takip Kodu: {yeni_kayit.tracking_code}). {yeni_kayit.privacy_reason} Kişisel veri koruması gereği yalnızca kurum yöneticisi ve takip kodunuzla siz görebilirsiniz.",
        )
        return redirect(f"{reverse('track_status')}?kod={yeni_kayit.tracking_code}")

    messages.success(
        request,
        f"Gönderiniz yapay zeka tarafından '{yeni_kayit.sentiment}' (%{yeni_kayit.effective_accuracy_true} Doğru / %{yeni_kayit.effective_accuracy_false} Yanlış payı) olarak analiz edildi ve yayınlandı! Takip kodunuz: {yeni_kayit.tracking_code}",
    )
    return redirect(f"{feed_url}#feedback-{yeni_kayit.id}")


@require_POST
def add_comment(request, pk):
    """
    Şikayetvar tarzı kurum akışındaki bir gönderiye yorum yapma:
    - E-posta doğrulamalı üye veya doğrulanmış kurum yetkilisi yorum yazabilir.
    - KVKK: Kişisel veri (T.C., telefon, e-posta, IBAN vb.) içeren herkese açık yorumlar engellenir.
    - Doğrulanmış kurum yetkilisi kendi kurumunun bildirimine yorum yazarsa Mavi Tikli Resmi Yanıt olarak işaretlenir.
    """
    feedback = get_object_or_404(Feedback, id=pk, is_public=True)
    default_feed = reverse('institution_feed', args=[feedback.institution_id])
    next_url = _safe_next_url(request, request.POST.get('next', ''), default_feed)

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
    if len(comment_text) > 1000:
        messages.error(request, "Yorum metni en fazla 1000 karakter olabilir.")
        return redirect(f"{next_url}#feedback-{feedback.id}")

    has_pii, pii_reason = detect_personal_info_regex(comment_text)
    if has_pii:
        messages.error(
            request,
            f"Herkese açık yorumlarda kişisel veri paylaşılamaz. {pii_reason} Lütfen kişisel bilgileri çıkarıp tekrar deneyin.",
        )
        return redirect(f"{next_url}#feedback-{feedback.id}")

    # Çift tıklama ile aynı yorumun 15 saniye içinde 2 kez kaydedilmesini önle
    recent_dup = FeedbackComment.objects.filter(
        feedback=feedback,
        user=request.user,
        text=comment_text,
        created_at__gte=timezone.now() - timedelta(seconds=15),
    ).exists()
    if recent_dup:
        messages.info(request, "Bu yorum zaten gönderildi.")
        return redirect(f"{next_url}#feedback-{feedback.id}")

    is_official = (
        is_institution_manager(request.user)
        and request.user.profile.institution_id == feedback.institution_id
        and feedback.institution.is_verified
    )

    comment_ai = analyze_short_comment(comment_text)
    FeedbackComment.objects.create(
        feedback=feedback,
        user=request.user,
        text=comment_text,
        sentiment=comment_ai['sentiment'],
        ai_accuracy_true=comment_ai['accuracy_true'],
        ai_accuracy_false=comment_ai['accuracy_false'],
        is_official_reply=is_official,
    )
    messages.success(
        request,
        "Doğrulanmış kurum yanıtınız (Mavi Tik) yayınlandı." if is_official else "Yorumunuz eklendi.",
    )
    return redirect(f"{next_url}#feedback-{feedback.id}")


# --- KURUM ÜYELİĞİ & MAVİ TİK DOĞRULAMA SİSTEMİ ---

@never_cache
def institution_register(request):
    """
    Kurumların kendi resmi alan adlarına ait e-posta (@kurumdomaini.com) ile
    doğrulama yaparak üye olmaları ve mavi tikli 'Doğrulanmış Hesap' almaları.
    """
    if is_institution_manager(request.user):
        return redirect('dashboard')

    claim_id = request.GET.get('kurum', '') or request.POST.get('claim_institution_id', '')
    claim_inst = None
    if str(claim_id).isdigit():
        claim_inst = Institution.objects.filter(id=int(claim_id), is_verified=False).first()

    unclaimed_institutions = Institution.objects.filter(is_active=True, is_verified=False).order_by('name')

    form_data = {
        'claim_institution_id': str(claim_inst.id) if claim_inst else '',
        'institution_name': request.POST.get('institution_name', claim_inst.name if claim_inst else '').strip(),
        'website_url': request.POST.get('website_url', claim_inst.website_url if claim_inst else '').strip(),
        'official_email': request.POST.get('official_email', '').strip().lower(),
        'username': request.POST.get('username', '').strip(),
    }
    error = None

    if request.method == 'POST':
        inst_name = form_data['institution_name']
        website_raw = form_data['website_url']
        official_email = form_data['official_email']
        username = form_data['username']
        password = request.POST.get('password', '')
        password2 = request.POST.get('password2', '')

        clean_url, domain = normalize_website_and_domain(website_raw)

        if not inst_name or len(inst_name) < 2:
            error = "Lütfen resmi kurum veya marka adını girin."
        elif not domain:
            error = "Lütfen kurumunuza ait geçerli bir web sitesi adresi girin (örn: https://samsun.edu.tr veya ornekfirma.com)."
        else:
            ok_corp, corp_err = validate_corporate_email(official_email, domain)
            if not ok_corp:
                error = corp_err
            elif not username or len(username) < 3 or not re.match(r'^[a-zA-Z0-9_.-]+$', username):
                error = "Yetkili kullanıcı adı en az 3 karakter olmalı ve yalnızca harf, rakam, _, ., - içermelidir."
            elif len(password) < 6:
                error = "Şifre en az 6 karakter olmalıdır."
            elif password != password2:
                error = "Girilen şifreler birbiriyle eşleşmiyor."
            else:
                # Aynı domain veya isimle ZATEN DOĞRULANMIŞ bir kurum varsa engelle
                already_verified = Institution.objects.filter(
                    Q(domain__iexact=domain) | Q(name__iexact=inst_name),
                    is_verified=True,
                ).first()
                if already_verified:
                    error = f"'{already_verified.name}' ({already_verified.domain or domain}) zaten doğrulanmış bir kurumsal hesaba sahip. Yönetici girişi yapabilirsiniz."
                else:
                    existing_email_user = User.objects.filter(email__iexact=official_email).first()
                    if existing_email_user and existing_email_user.is_active:
                        error = "Bu kurumsal e-posta adresi ile zaten aktif bir hesap bulunuyor."
                    elif User.objects.filter(username__iexact=username).exclude(
                        id=existing_email_user.id if existing_email_user else None
                    ).exists():
                        error = "Bu kullanıcı adı zaten alınmış."
                    else:
                        # Daha önce kullanıcıların hakkında şikayet yazdığı sahipsiz kurum varsa onu sahiplen
                        target_inst = (
                            claim_inst
                            or Institution.objects.filter(domain__iexact=domain, is_verified=False).first()
                            or Institution.objects.filter(name__iexact=inst_name, is_verified=False).first()
                        )
                        if target_inst:
                            target_inst.name = inst_name[:200]
                            target_inst.website_url = f"https://{domain}"
                            target_inst.domain = domain[:255]
                            target_inst.official_email = official_email
                            target_inst.is_active = True
                            target_inst.save()
                        else:
                            target_inst = Institution.objects.create(
                                name=inst_name[:200],
                                website_url=f"https://{domain}",
                                domain=domain[:255],
                                official_email=official_email,
                                is_active=True,
                                is_verified=False,
                                created_by_community=False,
                            )

                        if existing_email_user and not existing_email_user.is_active:
                            user = existing_email_user
                            user.username = username
                            user.email = official_email
                            user.set_password(password)
                            user.save()
                        else:
                            user = User.objects.create_user(
                                username=username,
                                email=official_email,
                                password=password,
                                is_active=False,
                            )

                        profile = _get_or_create_profile(user)
                        profile.institution = target_inst
                        profile.is_email_verified = False
                        profile.save(update_fields=['institution', 'is_email_verified'])

                        ok_mail, mail_msg, _ = create_and_send_verification_code(
                            email=official_email,
                            purpose=EmailVerificationCode.PURPOSE_INSTITUTION,
                            user=user,
                            institution=target_inst,
                            cooldown_seconds=10,
                        )
                        if not ok_mail:
                            error = mail_msg
                        else:
                            request.session['pending_inst_email'] = official_email
                            messages.info(request, mail_msg)
                            return redirect('institution_verify')

    return render(request, 'analyzer/institution_register.html', {
        'error': error,
        'form_data': form_data,
        'unclaimed_institutions': unclaimed_institutions,
        'is_member_verified': is_verified_member(request.user),
        'is_manager': is_institution_manager(request.user),
    })


def institution_verify(request):
    """Kurumsal e-postaya gelen 6 haneli kod ile Mavi Tikli Kurum Hesabı aktivasyonu."""
    email = request.POST.get('email', request.session.get('pending_inst_email', '')).strip().lower()
    error = None
    info_msg = None

    if request.method == 'POST':
        action = request.POST.get('action', 'verify')
        if action == 'resend':
            user = User.objects.filter(email__iexact=email).first()
            inst = user.profile.institution if (user and hasattr(user, 'profile') and user.profile.institution) else None
            if not user or not inst:
                error = "Bu kurumsal e-posta adresine ait bekleyen bir kurum başvurusu bulunamadı."
            else:
                ok_mail, mail_msg, _ = create_and_send_verification_code(
                    email=email,
                    purpose=EmailVerificationCode.PURPOSE_INSTITUTION,
                    user=user,
                    institution=inst,
                )
                if ok_mail:
                    request.session['pending_inst_email'] = email
                    info_msg = mail_msg
                else:
                    error = mail_msg
        else:
            code = request.POST.get('code', '').strip()
            ok_code, code_msg, record = verify_code(
                email=email,
                code=code,
                purpose=EmailVerificationCode.PURPOSE_INSTITUTION,
            )
            if not ok_code:
                error = code_msg
            else:
                user = (record.user if record and record.user else None) or User.objects.filter(email__iexact=email).first()
                inst = (record.institution if record and record.institution else None) or (
                    user.profile.institution if (user and hasattr(user, 'profile')) else None
                )
                if not user or not inst:
                    error = "Doğrulanacak kurum hesabı bulunamadı."
                else:
                    user.is_active = True
                    user.save(update_fields=['is_active'])

                    profile = _get_or_create_profile(user)
                    profile.institution = inst
                    profile.is_email_verified = True
                    profile.save(update_fields=['institution', 'is_email_verified'])

                    inst.is_verified = True
                    inst.official_email = email
                    inst.verified_at = timezone.now()
                    inst.is_active = True
                    inst.save(update_fields=['is_verified', 'official_email', 'verified_at', 'is_active'])

                    request.session.pop('pending_inst_email', None)
                    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
                    messages.success(
                        request,
                        f"Tebrikler! {inst.name} hesabı doğrulandı ve Mavi Tik (Doğrulanmış Hesap) rozeti aktif edildi. Artık kurumunuza gelen tüm bildirimlere resmi yanıt verebilirsiniz.",
                    )
                    return redirect('dashboard')

    return render(request, 'analyzer/institution_verify.html', {
        'email': email,
        'error': error,
        'info_msg': info_msg,
        'is_member_verified': is_verified_member(request.user),
        'is_manager': is_institution_manager(request.user),
    })


# --- BİREYSEL TOPLULUK ÜYELİĞİ ---

@never_cache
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


@never_cache
def member_login(request):
    """Topluluk üye girişi (kullanıcı adı veya e-posta ile)."""
    raw_next = request.GET.get('next') or request.POST.get('next') or ''
    next_url = _safe_next_url(request, raw_next, '')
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
            if hasattr(target_user, 'profile') and target_user.profile.is_institution_admin:
                request.session['pending_inst_email'] = target_user.email
                messages.warning(request, "Kurum hesabınız henüz doğrulanmamış. Kurumsal e-postanıza gelen 6 haneli kodu girin.")
                return redirect('institution_verify')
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


# --- TAKİP & KURUM YÖNETİCİSİ PANELİ ---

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

    current_institution = None
    if is_institution_manager(request.user):
        current_institution = request.user.profile.institution
        feedbacks = Feedback.objects.filter(institution=current_institution).select_related('institution', 'author').order_by('-created_at')
        kurum_adi = current_institution.name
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
        'hidden_count': feedbacks.filter(is_public=False).count(),
        'avg_accuracy': round(avg_accuracy, 1),
        'avg_consistency': round(avg_consistency, 1),
        'category_data': category_data,
        'kurum_adi': kurum_adi,
        'current_institution': current_institution,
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

    feedback.status = request.POST.get('status', feedback.status or 'Beklemede')
    feedback.admin_note = request.POST.get('admin_note', '').strip()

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
    next_url = _safe_next_url(request, request.POST.get('next', ''), '')
    if next_url:
        return redirect(next_url)
    return redirect('dashboard')


@login_required(login_url='/login/')
@require_POST
def toggle_feedback_privacy(request, pk):
    """Yönetici panelinden bir bildirimin herkese açık / KVKK gizli durumunu değiştirir."""
    if not is_institution_manager(request.user) and not request.user.is_superuser:
        return redirect('student_form')

    if is_institution_manager(request.user):
        feedback = get_object_or_404(Feedback, id=pk, institution=request.user.profile.institution)
    else:
        feedback = get_object_or_404(Feedback, id=pk)

    feedback.is_public = not feedback.is_public
    if not feedback.is_public and not feedback.privacy_reason:
        feedback.privacy_reason = "Kurum yöneticisi tarafından gizli (özel) olarak işaretlendi."
    feedback.save(update_fields=['is_public', 'privacy_reason'])

    durum = "herkese açık akışta yayınlandı" if feedback.is_public else "gizlendi (sadece yönetim ve takip koduyla görünür)"
    messages.info(request, f"{feedback.tracking_code} numaralı bildirim {durum}.")
    return redirect('dashboard')


@login_required(login_url='/login/')
@require_POST
def reanalyze_feedback(request, pk):
    """Mevcut bir geri bildirimi gelişmiş hibrit yapay zeka + KVKK taraması ile yeniden analiz eder."""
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
    if analiz.get('contains_personal_info'):
        feedback.contains_personal_info = True
        feedback.is_public = False
        feedback.privacy_reason = analiz.get('privacy_reason') or feedback.privacy_reason
    feedback.save()

    messages.success(request, f"{feedback.tracking_code} gelişmiş yapay zeka ve KVKK kontrolü ile yeniden analiz edildi.")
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
        'Tarih', 'Kurum', 'Takip Kodu', 'Görünürlük', 'KVKK Kişisel Veri',
        'Durum', 'Kategori', 'Geri Bildirim',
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
            tarih, f.institution.name, f.tracking_code,
            'Herkese Açık' if f.is_public else 'Gizli',
            'Evet' if f.contains_personal_info else 'Hayır',
            f.status, f.category, f.text,
            f.sentiment, f.score, f.effective_accuracy_true, f.effective_accuracy_false,
            f.ai_consistency_score, f.ai_urgency, (f.ai_solution or '').replace('\n', ' | '),
        ])
    return response


@api_view(['POST'])
def api_analyze(request):
    if _is_rate_limited(request, 'api_analyze', limit=20, window_seconds=60):
        return Response({'hata': 'Çok fazla istek gönderildi. Lütfen 1 dakika sonra tekrar deneyin.'}, status=429)
    text = str(request.data.get('text', '')).strip()
    if not text:
        return Response({'hata': 'Metin gönderin.'}, status=400)
    if len(text) > 2000:
        return Response({'hata': 'Metin en fazla 2000 karakter olabilir.'}, status=400)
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
        'kisisel_bilgi_iceriyor': analiz.get('contains_personal_info', False),
        'gizlilik_nedeni': analiz.get('privacy_reason', ''),
        'motor': analiz['engine'],
    })
