"""mevzuat.gov.tr istemcisi: resmî güncel tam metni çeker, madde ayıklar.

Veri kaynağı: https://www.mevzuat.gov.tr/MevzuatMetin/<id>.pdf (Cumhurbaşkanlığı
Mevzuat Bilgi Sistemi). Tam metin PDF olarak alınır, metne dönüştürülür ve istenen
madde regex ile ayıklanır. Çekilen metin süreç boyunca önbellekte tutulur.

Bütün istekler ortak.py kapısından geçer: kendini tanıtan User-Agent (tarayıcı taklidi
yok), site başına sıra (aynı anda tek istek, aralarında en az 1 sn) ve sert durma (403,
429, captcha, beklenen PDF ya da JSON yerine HTML: yeniden denenmez). Diğer HTTP ve ağ
hataları kısa bir Türkçe hata verir.
"""
from __future__ import annotations

import base64
import io
import re
import ssl
from importlib.resources import files

import certifi
import httpx
from pypdf import PdfReader

from . import ortak, registry

_BASE = "https://www.mevzuat.gov.tr/MevzuatMetin"
_ARAMA = "https://www.mevzuat.gov.tr/anasayfa/MevzuatDatatable"

# bağlantı 10 sn, okuma/yazma 30 sn: asılı kalan istek sunucuyu uzun süre meşgul etmesin
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def _ssl_baglami() -> ssl.SSLContext:
    """mevzuat.gov.tr, TLS zincirinde ara sertifikayı (GeoTrust TLS RSA CA G1)
    göndermiyor; tarayıcılar eksik halkayı kendileri indirir, Python indirmez.
    Doğrulama kapatılmaz: certifi köklerine resmî DigiCert ara sertifikası eklenir."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cadata=files("turk_hukuku_mevzuat").joinpath(
        "certs/geotrust-tls-rsa-ca-g1.pem").read_text())
    return ctx


_SSL = _ssl_baglami()

# basit süreç-içi önbellek: mevzuat_id -> tam metin
_CACHE: dict[str, str] = {}

# mevzuat.gov.tr arama uç noktasının kabul ettiği "nerede" değerleri
_NEREDE = {"Baslik", "Icerik", "Tumu"}


def _pdf_to_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


# Kurum ve kuruluş yönetmelikleri (7), üniversite yönetmelikleri (8) ve tebliğler (9)
# sitede ayrı bir klasörde sunulur: /MevzuatMetin/yonetmelik/<id>.pdf. Bunların ana
# klasördeki adresi 404 sayfasına yönlenir (Aralık 2026'da sitenin mevzuat sayfalarındaki
# PDF bağlantılarından doğrulandı; diğer türler ana klasörde).
_YONETMELIK_KLASORU = {"7", "8", "9"}


def _pdf_adresi(mevzuat_id: str) -> str:
    """mevzuat_id'nin resmî PDF adresi; türe göre doğru klasörü seçer."""
    if mevzuat_id.split(".", 1)[0] in _YONETMELIK_KLASORU:
        return f"{_BASE}/yonetmelik/{mevzuat_id}.pdf"
    return f"{_BASE}/{mevzuat_id}.pdf"


def tam_metin(kanun: str) -> dict:
    """Mevzuatın resmî güncel tam metnini döndürür.

    Kanunlar kısaltma/numara/kimlikle; diğer türler (yönetmelik, tebliğ, KHK, CBK…)
    tam kimlikle (tür.tertip.no) çağrılır.

    Dönen: {kanun, mevzuat_id, kaynak, uzunluk, metin}
    """
    mevzuat_id, ad, _ = registry.cozumle(kanun)
    kaynak = _pdf_adresi(mevzuat_id)
    if mevzuat_id not in _CACHE:
        veri = ortak.pdf_al(kaynak, timeout=_TIMEOUT, verify=_SSL)
        if veri is None:
            raise LookupError(
                f"{ad} ({mevzuat_id}) için resmî metin bulunamadı (sitede bu kimlikte metin "
                f"yok). Kimlik yanlış olabilir; mevzuat_ara ile kanunu bulup dönen "
                f"mevzuat_id'yi deneyin (ör. 1.5.6098)."
            )
        _CACHE[mevzuat_id] = _pdf_to_text(veri)
    metin = _CACHE[mevzuat_id]
    return {"kanun": ad, "mevzuat_id": mevzuat_id, "kaynak": kaynak,
            "uzunluk": len(metin), "metin": metin}


def _madde_ayikla(metin: str, no: int) -> str | None:
    bas = re.search(rf"(?im)^\s*(?:MADDE|Madde)\s*0*{no}\b", metin)
    if not bas:
        return None
    kalan = metin[bas.start() + 1:]
    son = re.search(rf"(?im)^\s*(?:MADDE|Madde)\s*0*{no + 1}\b", kalan)
    bitis = bas.start() + 1 + son.start() if son else bas.start() + 2500
    return re.sub(r"[ \t]+", " ", metin[bas.start():bitis]).strip()


def madde(kanun: str, madde_no: int) -> dict:
    """Bir kanunun belirli maddesinin resmî güncel metnini döndürür.

    Dönen: {kanun, madde_no, mevzuat_id, kaynak, metin, atif}
    `metin` None ise madde bulunamamıştır (numara yanlış ya da mülga olabilir).
    """
    tm = tam_metin(kanun)
    m = _madde_ayikla(tm["metin"], madde_no)
    return {
        "kanun": tm["kanun"],
        "madde_no": madde_no,
        "mevzuat_id": tm["mevzuat_id"],
        "kaynak": tm["kaynak"],
        "metin": m,
        "atif": f"{tm['kanun']} m.{madde_no} (kaynak: {tm['kaynak']})",
        "uyari": None if m else (
            f"m.{madde_no} metinde bulunamadı. Numara yanlış olabilir ya da madde "
            f"mülga/değişik olabilir. Kaynağı elle kontrol edin: {tm['kaynak']}"
        ),
    }


def _temizle(ad: str) -> str:
    """Arama sonucundaki vurgulama <span>'larını temizler."""
    return re.sub(r"<[^>]+>", "", ad).strip()


def ara(ifade: str, nerede: str = "Baslik", adet: int = 10) -> dict:
    """mevzuat.gov.tr'de kanun arar (yalnızca Kanunlar; MevzuatTur=1).

    nerede: "Baslik" (kanun adında), "Icerik" (tam metinde) ya da "Tumu".
    Dönen her sonuç `mevzuat_id` taşır; bu kimlik madde_getir/kanun_metni_getir'e
    doğrudan verilebilir (registry'de olmayan kanunlar dahil).
    """
    nerede = nerede if nerede in _NEREDE else "Baslik"
    adet = max(1, min(adet, 50))
    # Türkçe karakterler arama uç noktasında Base64 (UTF-8) olarak gönderiliyor
    b64 = base64.b64encode(ifade.encode("utf-8")).decode()
    bos_kolon = {"data": None, "name": "", "searchable": True,
                 "orderable": False, "search": {"value": "", "regex": False}}
    govde = {
        "draw": 1,
        "columns": [bos_kolon, bos_kolon, bos_kolon],
        "order": [],
        "start": 0,
        "length": adet,
        "search": {"value": "", "regex": False},
        "parameters": {"AranacakIfade": b64, "AranacakYer": nerede,
                       "TamCumle": False, "MevzuatTur": 1, "GenelArama": True},
    }
    veri = ortak.json_al("POST", _ARAMA, json=govde, timeout=_TIMEOUT, verify=_SSL)
    sonuclar = []
    for x in veri.get("data", []) or []:
        no = str(x.get("mevzuatNo", "")).strip()
        mid = f"{x.get('mevzuatTur')}.{x.get('mevzuatTertip')}.{no}"
        sonuclar.append({
            "ad": _temizle(x.get("mevAdi", "")),
            "no": no,
            "mevzuat_id": mid,
            "tur": x.get("mevzuatTurEnumString"),
            "kabul_tarihi": x.get("kabulTarih"),
            "resmi_gazete": x.get("resmiGazeteTarihi"),
            "kaynak": f"{_BASE}/{mid}.pdf",
        })
    return {"ifade": ifade, "nerede": nerede,
            "toplam": veri.get("recordsTotal", 0), "sonuclar": sonuclar}
