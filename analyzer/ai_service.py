import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from django.conf import settings

logger = logging.getLogger(__name__)

_LOCAL_BERT_PIPELINE = None
_LOCAL_BERT_FAILED = False

# Türkçe gelişmiş yerel duygu ve aciliyet sözlükleri (BERT + kural hibriti için)
POSITIVE_HINTS = {
    'teşekkür', 'tesekkur', 'harika', 'mükemmel', 'mukemmel', 'güzel', 'guzel',
    'temiz', 'hızlı', 'hizli', 'memnun', 'başarılı', 'basarili', 'kaliteli',
    'ilgili', 'güler yüzlü', 'guler yuzlu', 'iyi', 'süper', 'super', 'beğendim',
    'begendim', 'tebrik', 'verimli', 'düzenli', 'duzenli', 'sorunsuz', 'lezzetli',
    'yardımsever', 'yardimsever', 'rahat', 'modern', 'çözüldü', 'cozuldu',
}

NEGATIVE_HINTS = {
    'kötü', 'kotu', 'berbat', 'rezalet', 'bozuk', 'çalışmıyor', 'calismiyor',
    'kirli', 'pis', 'yavaş', 'yavas', 'kesiliyor', 'kesinti', 'soğuk', 'soguk',
    'pahalı', 'pahali', 'geç', 'gec', 'bekliyoruz', 'mağdur', 'magdur',
    'şikayet', 'sikayet', 'sorun', 'problem', 'yetersiz', 'ilgisiz', 'kaba',
    'eksik', 'arızalı', 'arizali', 'kopuyor', 'kalabalık', 'kalabalik',
    'zehirlenme', 'hijyen', 'kokuyor', 'koku', 'sıkıntı', 'sikinti', 'iptal',
    'çözülmüyor', 'cozulmuyor', 'haftalardır', 'haftalardir', 'aylardır', 'aylardir',
    'bıktık', 'biktik', 'saçma', 'sacma', 'yapılmıyor', 'yapilmiyor', 'yok',
}

URGENT_HINTS = {
    'acil', 'tehlike', 'tehlikeli', 'zehirlenme', 'yangın', 'elektrik kaçağı',
    'güvenlik', 'guvenlik', 'haftalardır', 'haftalardir', 'aylardır', 'aylardir',
    'tamamen çalışmıyor', 'hiç çalışmıyor', 'su akıyor', 'kaza', 'sağlık', 'saglik',
    'böcek', 'bocek', 'küf', 'kuf', 'bozulmuş', 'bozulmus',
}

CONCRETE_TIME_PLACE_HINTS = {
    'bugün', 'dün', 'sabah', 'öğle', 'akşam', 'saat', 'hafta', 'gündür', 'aydır',
    'kat', 'blok', 'bina', 'salon', 'oda', 'hat', 'otobüs', 'ring', 'wifi',
    'eduroam', 'yemek', 'çorba', 'tuvalet', 'lavabo', 'sınıf', 'amfi', 'sistem',
    'portal', 'sıra', 'kuyruk', 'masa', 'sandalye', 'klima', 'kalorifer', 'asansör',
}

CATEGORY_SOLUTIONS = {
    'Yemekhane': {
        'Olumsuz': (
            "1. {inst} yemekhane işletmesinde günlük porsiyon, sıcaklık ve hijyen denetimleri sıklaştırılmalıdır.\n"
            "2. Yoğun öğle saatlerinde sıra beklemeyi azaltmak için ek servis hattı ve menü planlama revizyonu yapılmalıdır.\n"
            "3. Öğrenci/personel geri bildirimlerine göre haftalık menü ve tedarikçi kalite puanlaması şeffaf biçimde yayınlanmalıdır."
        ),
        'Olumlu': (
            "1. {inst} yemekhane ekibinin mevcut hijyen, lezzet ve servis standardı korunarak personel takdir edilmelidir.\n"
            "2. Beğenilen menü ve servis düzeni standart prosedüre dönüştürülerek süreklilik sağlanmalıdır.\n"
            "3. Düzenli memnuniyet anketleriyle kalite seviyesi izlenmeye devam edilmelidir."
        ),
        'Nötr': (
            "1. {inst} yemekhane hizmetlerinde iyileştirmeye açık alanları netleştirmek için kısa geri bildirim formu sunulmalıdır.\n"
            "2. Menü çeşitliliği ve servis saatleri düzenli olarak gözden geçirilmelidir.\n"
            "3. Öğrenci temsilcileriyle dönemsel değerlendirme toplantısı yapılmalıdır."
        ),
    },
    'Kütüphane': {
        'Olumsuz': (
            "1. {inst} kütüphanesinde çalışma masası kapasitesi, sessizlik kuralları ve iklimlendirme düzenli olarak kontrol edilmelidir.\n"
            "2. Sınav dönemlerinde açık kalma saatleri uzatılarak masa rezervasyon veya yoğunluk takip sistemi devreye alınmalıdır.\n"
            "3. Kaynak/priz/aydınlatma eksikleri hızlı bakım kaydı açılarak 48 saat içinde giderilmelidir."
        ),
        'Olumlu': (
            "1. {inst} kütüphanesindeki sessiz, düzenli ve erişilebilir çalışma ortamının standartları korunmalıdır.\n"
            "2. Başarılı uygulamalar diğer çalışma salonlarına yaygınlaştırılmalı ve görevli personel motive edilmelidir.\n"
            "3. Yeni kaynak talepleri düzenli toplanarak kullanıcı memnuniyeti sürdürülmelidir."
        ),
        'Nötr': (
            "1. {inst} kütüphane kullanım yoğunluğu ve kaynak talepleri analiz edilmelidir.\n"
            "2. Sessiz çalışma ve grup çalışma alanlarının yönlendirmeleri netleştirilmelidir.\n"
            "3. Kullanıcı önerilerine göre çalışma saatleri gözden geçirilmelidir."
        ),
    },
    'İnternet': {
        'Olumsuz': (
            "1. {inst} Bilgi İşlem birimi şikayetin yaşandığı blok/katlardaki erişim noktalarını (AP) ve bant genişliği yükünü derhal incelemelidir.\n"
            "2. Yoğun saatlerde yaşanan kopma ve yavaşlamalar için kanal optimizasyonu, DHCP havuz kontrolü ve yük dengeleme uygulanmalıdır.\n"
            "3. Planlı bakım veya arıza durumları öğrencilere anlık durum sayfası üzerinden duyurulmalıdır."
        ),
        'Olumlu': (
            "1. {inst} ağ altyapısındaki yüksek hız ve kararlılık düzenli izleme (monitoring) ile korunmalıdır.\n"
            "2. Yoğun dönemler öncesinde kapasite testleri yapılarak mevcut memnuniyet sürdürülmelidir.\n"
            "3. Bilgi İşlem ekibinin başarılı performansı kurumsal raporlara yansıtılmalıdır."
        ),
        'Nötr': (
            "1. {inst} kampüs/kurum genelinde Wi-Fi kapsama haritası güncellenerek zayıf bölgeler tespit edilmelidir.\n"
            "2. Bağlantı ve kimlik doğrulama adımları için kısa rehberler görünür alanlara eklenmelidir.\n"
            "3. Periyodik hız testleriyle ağ kalitesi ölçülmelidir."
        ),
    },
    'Ders Programı': {
        'Olumsuz': (
            "1. {inst} ilgili fakülte/birim koordinatörlüğü çakışan veya verimsiz ders saatlerini yeniden değerlendirmelidir.\n"
            "2. Ders programı değişiklikleri dönem başlamadan makul süre önce tek bir resmi duyuru kanalından ilan edilmelidir.\n"
            "3. Öğrenci temsilcileri ve akademik danışmanların görüşleri alınarak dengeli haftalık dağılım planlanmalıdır."
        ),
        'Olumlu': (
            "1. {inst} ders programı planlamasında memnuniyet yaratan şablon gelecek dönemlerde de referans alınmalıdır.\n"
            "2. Planlama takvimi ve erken duyuru uygulaması standart hale getirilmelidir.\n"
            "3. Akademik birimlerle koordinasyon korunarak verimlilik sürdürülmelidir."
        ),
        'Nötr': (
            "1. {inst} ders ve sınav takvimlerinin erişilebilirliği ile duyuru netliği gözden geçirilmelidir.\n"
            "2. Seçmeli ders saatlerinde oluşabilecek çakışmalar ön kontrol listesiyle denetlenmelidir.\n"
            "3. Öğrencilerin programla ilgili önerileri dönem ortası anketiyle toplanmalıdır."
        ),
    },
    'Ulaşım': {
        'Olumsuz': (
            "1. {inst} ulaşım/ring sefer sıklıkları özellikle sabah ve çıkış pik saatlerinde yolcu yoğunluğuna göre artırılmalıdır.\n"
            "2. Belediye/ilgili ulaşım birimleriyle resmi koordinasyon kurularak durak bekleme süreleri kısaltılmalıdır.\n"
            "3. Anlık sefer saatleri ve güzergah değişiklikleri dijital panolardan veya mobil duyuruyla paylaşılmalıdır."
        ),
        'Olumlu': (
            "1. {inst} ulaşım ve ring organizasyonundaki düzenli sefer planı ve zamanında kalkış disiplini korunmalıdır.\n"
            "2. Memnuniyet sağlayan güzergah/saat modeli yoğun dönemlerde de desteklenmelidir.\n"
            "3. Sürücü ve ulaşım koordinasyon ekibine olumlu geri bildirim iletilmelidir."
        ),
        'Nötr': (
            "1. {inst} ring ve toplu taşıma duraklarındaki bilgilendirme tabelaları güncellenmelidir.\n"
            "2. Sefer saatlerinin ders giriş-çıkış saatleriyle uyumu periyodik olarak kontrol edilmelidir.\n"
            "3. Alternatif güzergah ve yoğunluk verileri izlenmelidir."
        ),
    },
    'Temizlik': {
        'Olumsuz': (
            "1. {inst} destek hizmetleri birimi bildirilen ortak alan, sınıf ve lavabolar için acil temizlik ve dezenfeksiyon gerçekleştirmelidir.\n"
            "2. Yoğun kullanılan alanlarda vardiya bazlı temizlik kontrol çizelgesi (imzalı/QR takipli) zorunlu hale getirilmelidir.\n"
            "3. Sabun, kağıt havlu ve çöp kutusu gibi sarf malzemelerinin düzenli ikmali günlük denetimle takip edilmelidir."
        ),
        'Olumlu': (
            "1. {inst} temizlik ve hijyen ekibinin yüksek standartlı çalışması takdir edilerek motivasyon desteklenmelidir.\n"
            "2. Mevcut vardiya ve kontrol düzeni tüm binalarda standart olarak uygulanmaya devam edilmelidir.\n"
            "3. Sarf malzeme stok takibi aksatılmadan sürdürülmelidir."
        ),
        'Nötr': (
            "1. {inst} ortak kullanım alanlarında günlük temizlik periyotları yoğunluğa göre gözden geçirilmelidir.\n"
            "2. Alanlara hızlı bakım/temizlik bildirim QR kodları yerleştirilmelidir.\n"
            "3. Haftalık hijyen denetim raporları birim yöneticileriyle paylaşılmalıdır."
        ),
    },
}


def _get_local_bert():
    global _LOCAL_BERT_PIPELINE, _LOCAL_BERT_FAILED
    if not getattr(settings, 'AI_ENABLE_LOCAL_BERT', True):
        return None
    if _LOCAL_BERT_PIPELINE is not None:
        return _LOCAL_BERT_PIPELINE
    if _LOCAL_BERT_FAILED:
        return None
    try:
        from transformers import pipeline
        logger.info("Yerel BERT duygu analizi modeli yükleniyor...")
        _LOCAL_BERT_PIPELINE = pipeline(
            "sentiment-analysis",
            model="savasy/bert-base-turkish-sentiment-cased",
        )
        return _LOCAL_BERT_PIPELINE
    except Exception as exc:
        logger.warning("Yerel BERT modeli yüklenemedi, kural tabanlı yedek kullanılacak: %s", exc)
        _LOCAL_BERT_FAILED = True
        return None


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return round(max(low, min(high, float(value))), 1)


def _extract_json_block(raw_text: str) -> Optional[Dict[str, Any]]:
    raw_text = (raw_text or '').strip()
    if not raw_text:
        return None
    # Markdown code fence temizliği
    if raw_text.startswith('```'):
        raw_text = re.sub(r'^```(?:json)?\s*', '', raw_text, flags=re.IGNORECASE)
        raw_text = re.sub(r'\s*```$', '', raw_text)
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        match = re.search(r'\{.*\}', raw_text, flags=re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                return None
    return None


def _call_gemini_json(prompt: str, timeout: int = 18) -> Optional[Dict[str, Any]]:
    api_key = getattr(settings, 'GEMINI_API_KEY', '').strip()
    if not api_key:
        return None

    primary_model = getattr(settings, 'GEMINI_MODEL', 'gemini-3.1-flash-lite').strip() or 'gemini-3.1-flash-lite'
    candidate_models = [primary_model]
    for fallback_model in ('gemini-3.1-flash-lite', 'gemini-3-flash-preview', 'gemini-flash-latest'):
        if fallback_model not in candidate_models:
            candidate_models.append(fallback_model)

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }
    encoded = json.dumps(payload).encode('utf-8')

    for model in candidate_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={
                'Content-Type': 'application/json',
                'x-goog-api-key': api_key,
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode('utf-8'))
            candidates = body.get('candidates') or []
            if not candidates:
                continue
            parts = candidates[0].get('content', {}).get('parts') or []
            if not parts:
                continue
            text_out = parts[0].get('text', '')
            parsed = _extract_json_block(text_out)
            if parsed is not None:
                parsed['_used_model'] = model
                return parsed
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
            logger.warning("Gemini API (%s) çağrısı başarısız: %s", model, exc)
            continue

    return None


def _normalize_sentiment(value: str) -> str:
    low = (value or '').strip().lower()
    if 'olumlu' in low or 'pos' in low:
        return 'Olumlu'
    if 'olumsuz' in low or 'neg' in low:
        return 'Olumsuz'
    return 'Nötr'


def _normalize_urgency(value: str, sentiment: str) -> str:
    low = (value or '').strip().lower()
    if 'acil' in low or 'kritik' in low:
        return 'Acil'
    if 'yüksek' in low or 'yuksek' in low or 'high' in low:
        return 'Yüksek'
    if 'düşük' in low or 'dusuk' in low or 'low' in low:
        return 'Düşük'
    if 'orta' in low or 'med' in low:
        return 'Orta'
    return 'Düşük' if sentiment == 'Olumlu' else 'Orta'


def detect_personal_info_regex(text: str) -> tuple[bool, str]:
    """
    KVKK / Kişisel Veri (PII) hızlı kural tabanlı tespit motoru.
    T.C. kimlik, telefon, e-posta, IBAN, kart no, öğrenci/sicil no ve açık ev adresi tarar.
    """
    clean = (text or '').strip()
    if not clean:
        return False, ''

    findings = []

    if re.search(r'(?<!\d)[1-9]\d{10}(?!\d)', clean):
        findings.append("T.C. kimlik / 11 haneli numara")
    if re.search(r'(?:\+90|0)\s*5\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}', clean) or re.search(
        r'(?:\+90|0)\s*[234]\d{2}[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}', clean
    ):
        findings.append("telefon numarası")
    if re.search(r'[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}', clean):
        findings.append("e-posta adresi")
    if re.search(r'\bTR\s*\d{2}(?:\s*\d{4}){5}\s*\d{2}\b', clean, flags=re.IGNORECASE):
        findings.append("IBAN bilgisi")
    if re.search(r'\b(?:\d{4}[\s\-]?){3}\d{4}\b', clean):
        findings.append("kart numarası")
    if re.search(
        r'(?:öğrenci\s*no|ogrenci\s*no|okul\s*no|tc\s*no|t\.c\.|tc\s*kimlik|sicil\s*no|pasaport\s*no)\s*[:=\-]?\s*[a-zA-Z0-9]{4,}',
        clean,
        flags=re.IGNORECASE,
    ):
        findings.append("öğrenci / kimlik / sicil numarası")
    if re.search(
        r'(?:mah\.|mahallesi).{0,50}(?:sok\.|sokağı|sokagi|cad\.|caddesi).{0,40}(?:no[:\s]*\d+|daire[:\s]*\d+)',
        clean,
        flags=re.IGNORECASE,
    ):
        findings.append("açık ikamet adresi")

    if findings:
        return True, "KVKK Koruması: Metinde " + ", ".join(findings) + " tespit edildi."
    return False, ''


SPAM_PATTERNS = [
    r'telegra\.ph',
    r'\$[0-9,]{4,}',
    r'google\s*(1st|first)\s*page',
    r'google.?s\s+search\s+index',
    r'online\s+visibility',
    r'rank\s+higher\s+on\s+google',
    r'seo\s+(service|agency|offer|package)',
    r'crypto\s+profit|bitcoin\s+double',
]


def detect_spam_or_gibberish(text: str) -> tuple[bool, str]:
    """
    Reklam/SEO spam linklerini ve anlamsız rastgele tuşlamaları tespit eder.
    """
    clean = (text or '').strip()
    if len(clean) < 5:
        return True, "Metin anlamlı bir geri bildirim oluşturmak için çok kısa."

    low = clean.lower()
    for pat in SPAM_PATTERNS:
        if re.search(pat, low, flags=re.IGNORECASE):
            return True, "Reklam, SEO spam veya şüpheli bağlantı tespit edildiği için gönderim reddedildi."

    words = re.findall(r'[a-zA-ZçğıöşüÇĞİÖŞÜ]+', low)
    if not words:
        return True, "Lütfen anlamlı kelimeler içeren bir açıklama yazın."

    # Türkçe/İngilizce ünlü harf oranı çok düşük tek kelimelik/anlamsız tuşlama kontrolü
    vowels = set('aeıioöuü')
    letters = ''.join(words)
    if len(letters) >= 6:
        vowel_ratio = sum(1 for ch in letters if ch in vowels) / len(letters)
        if vowel_ratio < 0.14 and len(words) <= 4:
            return True, "Metin anlamsız rastgele karakter dizisi olarak algılandı. Lütfen anlaşılır bir Türkçe açıklama yazın."

    return False, ''


def _analyze_with_gemini(text: str, category: str, institution_name: str) -> Optional[Dict[str, Any]]:
    prompt = f"""Sen Türkiye'deki üniversiteler ve kurumlar için çalışan kıdemli bir Yapay Zeka Geri Bildirim Analisti ve Kurumsal Danışmansın.
Aşağıdaki kullanıcı geri bildirimini derinlemesine analiz et ve YALNIZCA geçerli bir JSON nesnesi döndür.

Kurum: {institution_name}
Kategori: {category}
Kullanıcı Metni: "{text}"

İstenen JSON alanları:
- "sentiment": "Olumlu", "Olumsuz" veya "Nötr"
- "score": 0 ile 100 arasında duygu şiddeti/güven puanı (float)
- "accuracy_true": 50 ile 99 arasında yapay zekanın bu duygu ve durum tespitindeki doğruluk/güven yüzdesi (float)
- "accuracy_false": (100 - accuracy_true) yanılma/belirsizlik yüzdesi (float)
- "consistency_score": 0 ile 100 arasında metnin ne kadar somut, tutarlı, açıklayıcı ve kurumsal olarak doğrulanabilir olduğu (float)
- "consistency_note": Somutluk ve tutarlılık puanının 1-2 cümlelik Türkçe gerekçesi
- "urgency": "Düşük", "Orta", "Yüksek" veya "Acil"
- "summary": Yorumun neden olumlu/olumsuz/nötr değerlendirildiğini, altta yatan temel sorunu veya memnuniyet unsurunu anlatan 2-3 cümlelik gelişmiş Türkçe değerlendirme
- "solution": {institution_name} kurumunun "{category}" birimi için uygulanabilir, net ve numaralandırılmış (1., 2., 3.) somut Türkçe çözüm/iyileştirme önerisi
- "contains_personal_info": true veya false. Metinde T.C. kimlik no, telefon numarası, e-posta adresi, IBAN, öğrenci/sipariş/sicil numarası, açık ev adresi, gerçek şahıs adı-soyadı ifşası veya özel sağlık/kişisel veri varsa true; yalnızca kurum/bina/hizmet hakkında genel yorum varsa false.
- "privacy_reason": contains_personal_info true ise 1 kısa cümlelik Türkçe KVKK gizleme gerekçesi, false ise boş string ""

Kurallar:
- İroni, kinaye, dolaylı eleştiri veya karışık duyguları dikkatlice yakala.
- Metin çok kısa, anlamsız veya çelişkiliyse consistency_score değerini düşük ver ve bunu consistency_note içinde belirt.
- Çıktıda JSON dışında hiçbir metin yazma."""

    data = _call_gemini_json(prompt)
    if not data:
        return None

    sentiment = _normalize_sentiment(str(data.get('sentiment', 'Nötr')))
    accuracy_true = _clamp(data.get('accuracy_true', data.get('score', 85.0)), 50.0, 99.5)
    accuracy_false = _clamp(100.0 - accuracy_true, 0.5, 50.0)
    score = _clamp(data.get('score', accuracy_true), 1.0, 100.0)
    consistency_score = _clamp(data.get('consistency_score', 75.0), 5.0, 100.0)
    urgency = _normalize_urgency(str(data.get('urgency', 'Orta')), sentiment)
    summary = str(data.get('summary', '')).strip()
    solution = str(data.get('solution', '')).strip()
    consistency_note = str(data.get('consistency_note', '')).strip()[:295]

    regex_pii, regex_reason = detect_personal_info_regex(text)
    ai_pii = bool(data.get('contains_personal_info', False))
    ai_privacy_reason = str(data.get('privacy_reason', '')).strip()[:295]
    contains_pii = regex_pii or ai_pii
    privacy_reason = regex_reason if regex_pii else (ai_privacy_reason if ai_pii else '')
    if contains_pii and not privacy_reason:
        privacy_reason = "KVKK Koruması: Yapay zeka tarafından kişisel veri içerdiği tespit edildi."

    if not summary or not solution:
        return None

    return {
        'sentiment': sentiment,
        'score': score,
        'accuracy_true': accuracy_true,
        'accuracy_false': accuracy_false,
        'consistency_score': consistency_score,
        'consistency_note': consistency_note or "Metnin somutluk ve tutarlılık düzeyi yapay zeka tarafından değerlendirildi.",
        'urgency': urgency,
        'summary': summary,
        'solution': solution,
        'contains_personal_info': contains_pii,
        'privacy_reason': privacy_reason,
        'engine': f"Gemini AI ({data.get('_used_model') or getattr(settings, 'GEMINI_MODEL', 'gemini-3.1-flash-lite')})",
    }


def _evaluate_consistency_local(text: str, category: str, pos_hits: int, neg_hits: int) -> tuple[float, str]:
    clean = (text or '').strip()
    words = re.findall(r'\w+', clean.lower())
    word_count = len(words)
    low = clean.lower()

    score = 45.0
    reasons = []

    if word_count >= 15:
        score += 22.0
        reasons.append("detaylı anlatım")
    elif word_count >= 7:
        score += 12.0
        reasons.append("yeterli açıklama")
    else:
        score -= 15.0
        reasons.append("metin oldukça kısa")

    concrete_hits = sum(1 for kw in CONCRETE_TIME_PLACE_HINTS if kw in low)
    if concrete_hits >= 2:
        score += 18.0
        reasons.append("somut yer/zaman/durum bilgisi içeriyor")
    elif concrete_hits == 1:
        score += 10.0
        reasons.append("kısmi somut detay var")
    else:
        reasons.append("somut tarih/yer detayı sınırlı")

    if category and category.lower() in low:
        score += 8.0

    # Aynı anda güçlü çelişkili sinyal varsa tutarlılığı hafifçe düşür
    if pos_hits > 0 and neg_hits > 0:
        score -= 8.0
        reasons.append("hem olumlu hem olumsuz ifadeler bir arada")

    # Tekrarlı harf veya anlamsız spam kontrolü
    if re.search(r'(.)\1{4,}', low) or word_count < 3:
        score -= 22.0
        reasons.append("doğrulanabilir detay eksikliği")

    score = _clamp(score, 15.0, 96.0)
    note = f"Somutluk analizi ({', '.join(reasons[:3])})."
    return score, note


def _build_local_solution(text: str, category: str, sentiment: str, institution_name: str) -> str:
    low = (text or '').lower()
    cat_map = CATEGORY_SOLUTIONS.get(category)
    if cat_map and sentiment in cat_map:
        base = cat_map[sentiment].format(inst=institution_name)
    elif sentiment == 'Olumsuz':
        base = (
            f"1. {institution_name} ilgili birimi bildirilen sorunu yerinde inceleyip kök neden analizi yapmalıdır.\n"
            f"2. Kısa vadeli geçici çözüm ve kalıcı iyileştirme takvimi oluşturularak takip kodu üzerinden paylaşılmalıdır.\n"
            f"3. Benzer şikayetlerin tekrarlanmaması için sorumlu birim tarafından haftalık kalite takibi yapılmalıdır."
        )
    elif sentiment == 'Olumlu':
        base = (
            f"1. {institution_name} ilgili birimindeki memnuniyet oluşturan hizmet standardı korunmalıdır.\n"
            f"2. Olumlu geri bildirim sorumlu ekiple paylaşılarak kurumsal motivasyon desteklenmelidir.\n"
            f"3. Başarılı uygulama örnekleri diğer birimlere de yaygınlaştırılmalıdır."
        )
    else:
        base = (
            f"1. {institution_name} yönetimi bu geri bildirimdeki öneri ve beklentileri ilgili birime aktarmalıdır.\n"
            f"2. Kullanıcının beklentisini netleştirmek adına takip sistemi üzerinden bilgilendirici dönüş yapılmalıdır.\n"
            f"3. Dönemsel iyileştirme planına alınarak süreç izlenmelidir."
        )

    extras = []
    if any(k in low for k in ('hijyen', 'kirli', 'pis', 'böcek', 'koku')):
        extras.append("Ek Not: Hijyen/sağlık boyutu içerdiğinden aynı gün içinde saha denetimi önerilir.")
    elif any(k in low for k in ('pahalı', 'ücret', 'fiyat', 'zam')):
        extras.append("Ek Not: Fiyat/maliyet hassasiyeti bulunduğu için şeffaf tarife bilgilendirmesi faydalı olacaktır.")
    elif any(k in low for k in ('kaba', 'ilgisiz', 'saygısız', 'tavır')):
        extras.append("Ek Not: İletişim kaynaklı memnuniyetsizlik için personel iletişim eğitimi ve geri bildirim görüşmesi önerilir.")
    elif any(k in low for k in ('wifi', 'eduroam', 'kopuyor', 'yavaş', 'çekmiyor')):
        extras.append("Ek Not: Bölgesel sinyal ölçümü ve erişim noktası yoğunluk raporu çıkarılması önerilir.")

    return f"{base}\n{extras[0]}" if extras else base


def _analyze_with_local_hybrid(text: str, category: str, institution_name: str) -> Dict[str, Any]:
    clean = (text or '').strip()
    low = clean.lower()

    pos_hits = sum(1 for w in POSITIVE_HINTS if w in low)
    neg_hits = sum(1 for w in NEGATIVE_HINTS if w in low)
    urgent_hits = sum(1 for w in URGENT_HINTS if w in low)

    bert = _get_local_bert()
    engine = "Yerel Akıllı Analiz Motoru"
    sentiment = 'Nötr'
    raw_conf = 72.0

    if bert is not None:
        try:
            # BERT max 512 token güvenliği için metni kırp
            result = bert(clean[:1000])[0]
            label = str(result.get('label', '')).lower()
            raw_conf = float(result.get('score', 0.75)) * 100.0
            if 'pos' in label:
                sentiment = 'Olumlu'
            elif 'neg' in label:
                sentiment = 'Olumsuz'
            else:
                sentiment = 'Nötr'
            engine = "Yerel BERT + Akıllı Kural Motoru"
        except Exception as exc:
            logger.warning("BERT çıkarım hatası: %s", exc)

    # Kural tabanlı iyileştirme: karışık/belirsiz cümleleri veya BERT olmadığında sınıflandırmayı düzelt
    if engine == "Yerel Akıllı Analiz Motoru":
        if neg_hits > pos_hits:
            sentiment = 'Olumsuz'
            raw_conf = min(95.0, 68.0 + (neg_hits - pos_hits) * 7.5)
        elif pos_hits > neg_hits:
            sentiment = 'Olumlu'
            raw_conf = min(95.0, 68.0 + (pos_hits - neg_hits) * 7.5)
        else:
            sentiment = 'Nötr'
            raw_conf = 64.0
    else:
        # BERT çok düşük güvenliyse veya güçlü karma ifadeler varsa Nötr'e yumuşat
        if raw_conf < 60.0:
            sentiment = 'Nötr'
        elif pos_hits >= 2 and neg_hits >= 2 and raw_conf < 82.0:
            sentiment = 'Nötr'
        elif sentiment == 'Olumlu' and neg_hits >= 2 and pos_hits == 0 and raw_conf < 85.0:
            sentiment = 'Olumsuz'
            raw_conf = max(76.0, raw_conf)

    # Doğruluk ve yanılma payı hesabı
    word_count = len(re.findall(r'\w+', low))
    length_penalty = 8.0 if word_count < 4 else (0.0 if word_count >= 8 else 3.0)
    mixed_penalty = 9.0 if (pos_hits > 0 and neg_hits > 0) else 0.0
    accuracy_true = _clamp(raw_conf - length_penalty - mixed_penalty, 52.0, 98.5)
    accuracy_false = _clamp(100.0 - accuracy_true, 1.5, 48.0)

    consistency_score, consistency_note = _evaluate_consistency_local(clean, category, pos_hits, neg_hits)

    if sentiment == 'Olumsuz' and (urgent_hits > 0 or accuracy_true >= 92.0):
        urgency = 'Acil' if urgent_hits > 0 else 'Yüksek'
    elif sentiment == 'Olumsuz':
        urgency = 'Orta'
    elif sentiment == 'Nötr':
        urgency = 'Orta'
    else:
        urgency = 'Düşük'

    if sentiment == 'Olumsuz':
        summary = (
            f"Bu geri bildirim {institution_name} - {category} alanında net bir memnuniyetsizlik/sorun bildirmektedir. "
            f"Yapay zeka sınıflandırma güveni %{accuracy_true} (yanılma payı %{accuracy_false}), "
            f"metnin somutluk ve tutarlılık düzeyi %{consistency_score} olarak ölçülmüştür. Öncelik seviyesi: {urgency}."
        )
    elif sentiment == 'Olumlu':
        summary = (
            f"Bu geri bildirim {institution_name} - {category} hizmetine yönelik olumlu deneyim ve memnuniyet içermektedir. "
            f"Yapay zeka sınıflandırma güveni %{accuracy_true} (yanılma payı %{accuracy_false}), "
            f"somutluk/tutarlılık düzeyi %{consistency_score} olarak belirlenmiştir."
        )
    else:
        summary = (
            f"Bu geri bildirim {institution_name} - {category} kapsamında nötr, bilgilendirici veya hem olumlu hem olumsuz unsurlar barındıran bir değerlendirmedir. "
            f"Analiz güveni %{accuracy_true} (belirsizlik %{accuracy_false}), somutluk/tutarlılık puanı %{consistency_score} düzeyindedir."
        )

    solution = _build_local_solution(clean, category, sentiment, institution_name)
    contains_pii, privacy_reason = detect_personal_info_regex(clean)

    return {
        'sentiment': sentiment,
        'score': _clamp(raw_conf, 1.0, 100.0),
        'accuracy_true': accuracy_true,
        'accuracy_false': accuracy_false,
        'consistency_score': consistency_score,
        'consistency_note': consistency_note,
        'urgency': urgency,
        'summary': summary,
        'solution': solution,
        'contains_personal_info': contains_pii,
        'privacy_reason': privacy_reason,
        'engine': engine,
    }


def analyze_feedback_advanced(text: str, category: str = 'Genel', institution_name: str = 'Kurum') -> Dict[str, Any]:
    """
    Gelişmiş Hibrit Duygu Analizi:
    1) GEMINI_API_KEY tanımlıysa Google Gemini API ile derin analiz + kuruma özel çözüm önerisi üretir.
    2) Anahtar yoksa veya bağlantı başarısızsa Yerel BERT + Akıllı Türkçe Kural Motoru devreye girer.
    """
    gemini_result = _analyze_with_gemini(text, category, institution_name)
    if gemini_result:
        return gemini_result
    return _analyze_with_local_hybrid(text, category, institution_name)


def analyze_short_comment(text: str) -> Dict[str, Any]:
    """Topluluk yorumları için Gemini API + yerel yedekli duygu ve doğruluk yüzdesi analizi."""
    prompt = f"""Aşağıdaki kısa Türkçe topluluk yorumunun duygusunu ve yapay zeka doğruluk/yanılma yüzdesini belirle.
YALNIZCA geçerli bir JSON nesnesi döndür.

Yorum: "{text}"

JSON alanları:
- "sentiment": "Olumlu", "Olumsuz" veya "Nötr"
- "accuracy_true": 50 ile 99 arası doğruluk/güven yüzdesi (float)
- "accuracy_false": (100 - accuracy_true) yanılma payı yüzdesi (float)"""

    data = _call_gemini_json(prompt, timeout=10)
    if data:
        sentiment = _normalize_sentiment(str(data.get('sentiment', 'Nötr')))
        acc_true = _clamp(data.get('accuracy_true', 84.0), 50.0, 99.0)
        acc_false = _clamp(100.0 - acc_true, 1.0, 50.0)
        return {
            'sentiment': sentiment,
            'accuracy_true': acc_true,
            'accuracy_false': acc_false,
        }

    res = _analyze_with_local_hybrid(text, category='Yorum', institution_name='Topluluk')
    return {
        'sentiment': res['sentiment'],
        'accuracy_true': res['accuracy_true'],
        'accuracy_false': res['accuracy_false'],
    }


def evaluate_admin_reply(
    feedback_text: str,
    category: str,
    institution_name: str,
    admin_note: str,
    status: str = 'İnceleniyor',
) -> Dict[str, Any]:
    """
    Kurum yöneticisinin yazdığı yanıtın şikayeti ne kadar doğru, somut ve yeterli çözdüğünü değerlendirir.
    """
    note = (admin_note or '').strip()
    if not note:
        return {
            'accuracy_true': None,
            'accuracy_false': None,
            'evaluation': '',
        }

    prompt = f"""Bir kullanıcı geri bildirimi ve kurum yöneticisinin yazdığı yanıt aşağıdadır.
Kurum yöneticisinin yanıtının sorunu ne kadar doğru, yapıcı ve tatmin edici şekilde ele aldığını puanla.
YALNIZCA geçerli bir JSON nesnesi döndür.

Kurum: {institution_name}
Kategori: {category}
Durum: {status}
Kullanıcı Şikayeti/Yorumu: "{feedback_text}"
Kurum Yöneticisinin Yanıtı: "{note}"

JSON alanları:
- "accuracy_true": 10 ile 99 arası yanıtın doğruluk/çözüm yeterlilik yüzdesi (float)
- "accuracy_false": (100 - accuracy_true) eksiklik/yetersizlik yüzdesi (float)
- "evaluation": 1-2 cümlelik Türkçe değerlendirme"""

    data = _call_gemini_json(prompt, timeout=14)
    if data and data.get('evaluation'):
        acc_true = _clamp(data.get('accuracy_true', 78.0), 10.0, 99.0)
        acc_false = _clamp(100.0 - acc_true, 1.0, 90.0)
        return {
            'accuracy_true': acc_true,
            'accuracy_false': acc_false,
            'evaluation': str(data.get('evaluation', '')).strip()[:500],
        }

    # Yerel yedek yanıt değerlendirici
    words = re.findall(r'\w+', note.lower())
    action_keywords = {
        'incelendi', 'çözüldü', 'giderildi', 'yapıldı', 'planlandı', 'ekip',
        'birim', 'kontrol', 'bakım', 'onarım', 'düzenlendi', 'teşekkür',
        'iletildi', 'takip', 'güncellendi', 'iyileştirme', 'denetim',
    }
    action_hits = sum(1 for k in action_keywords if k in note.lower())
    score = 52.0
    if len(words) >= 12:
        score += 20.0
    elif len(words) >= 6:
        score += 12.0
    else:
        score -= 10.0

    score += min(22.0, action_hits * 7.5)
    if status == 'Çözüldü' and action_hits >= 1:
        score += 5.0

    acc_true = _clamp(score, 25.0, 96.0)
    acc_false = _clamp(100.0 - acc_true, 4.0, 75.0)
    if acc_true >= 80:
        ev = "Kurum yanıtı somut aksiyon ve bilgilendirme içerdiği için yüksek oranda yeterli değerlendirildi."
    elif acc_true >= 60:
        ev = "Kurum yanıtı durumu ele alıyor ancak çözüm takvimi veya detay eklenerek daha da güçlendirilebilir."
    else:
        ev = "Kurum yanıtı oldukça kısa; kullanıcıyı tatmin etmek için atılan somut adımların detaylandırılması önerilir."

    return {
        'accuracy_true': acc_true,
        'accuracy_false': acc_false,
        'evaluation': ev,
    }
