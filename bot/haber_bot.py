"""anthropicnews haber botu, 1. sürüm.

Ne yapar:
  1. Anthropic'in resmi haber sayfasını (anthropic.com/news) okur.
  2. Daha önce görmediği haberleri bulur.
  3. Her yeni haber için sablon/post.html şablonundan bir gönderi resmi üretir.

Bu sürüm Instagram'a PAYLAŞMAZ. Paylaşım sonraki aşamada eklenecek.

Çalışma biçimleri:
  - Normal: yeni haberleri bulur, resim üretir, "görüldü" olarak kaydeder.
  - Deneme (DENEME=evet): en yeni haberin resmini gorseller/deneme.jpg olarak üretir,
    kayıt tutulan listeye dokunmaz.
  - İlk kurulum: kayıt listesi boşsa sayfadaki tüm haberleri "görüldü" işaretler,
    hiçbirini resme çevirmez (eski haberler paylaşılmasın diye).
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

KOK = pathlib.Path(__file__).resolve().parent.parent
SITE = "https://www.anthropic.com"
ADRES = SITE + "/news"
DURUM_DOSYASI = KOK / "data" / "paylasilan.json"
AY_DOSYASI = KOK / "data" / "son_ay.txt"
GORSEL_KLASORU = KOK / "gorseller"
TANI_KLASORU = KOK / "data" / "tani"
SABLON = KOK / "sablon" / "post.html"

# Bir kontrolde en fazla kaç yeni haber işlensin (sayfa yapısı bozulursa binlerce gönderi çıkmasın).
EN_FAZLA_YENI = 3
# Sayfadan bu sayıdan az haber okunursa sayfa yapısı değişmiş sayılır ve bot durur.
EN_AZ_HABER = 5

AYLAR_EN = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
            "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}
AYLAR_TR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
            "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
TARIH_DESENI = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? (\d{1,2}), (\d{4})\b")


def temizle(metin):
    """Fazla boşlukları ve görünmez boşluk karakterlerini temizler."""
    return re.sub(r"\s+", " ", metin.replace("\u00a0", " ")).strip()


def sayfayi_indir():
    son_hata = None
    for deneme in range(3):
        try:
            cevap = requests.get(
                ADRES,
                headers={
                    "User-Agent": "anthropicnews-haber-botu (+https://github.com/yigitardaozturk/anthropic-haber-botu)",
                    "Accept-Language": "en",
                },
                timeout=30,
            )
            cevap.raise_for_status()
            return cevap.text
        except requests.RequestException as hata:
            son_hata = hata
            time.sleep(5 * (deneme + 1))
    raise SystemExit(f"HATA: Haber sayfası indirilemedi: {son_hata}")


def haberleri_ayikla(html_metni):
    """Sayfadaki 'All news' listesinden haberleri çıkarır.

    Her haber: başlık (h3 içindeki bağlantı), adres, tarih ve (varsa) açıklama.
    """
    soup = BeautifulSoup(html_metni, "html.parser")
    haberler = []
    gorulen_adresler = set()

    for baslik_etiketi in soup.find_all("h3"):
        baglanti = baslik_etiketi.find("a", href=True)
        if not baglanti:
            continue
        adres = urljoin(SITE, baglanti["href"])
        if not adres.startswith(SITE + "/") or adres in gorulen_adresler:
            continue
        baslik = temizle(baglanti.get_text(" "))
        if not baslik:
            continue

        # Başlıktan yukarı doğru çıkarak bu habere ait tarihi içeren kutuyu bul.
        kutu = baslik_etiketi
        tarih = None
        for _ in range(6):
            kutu = kutu.parent
            if kutu is None:
                break
            baslikli = [h for h in kutu.find_all("h3") if h.find("a", href=True)]
            if len(baslikli) > 1:
                break  # kutu birden fazla haberi kapsıyor, yanlış kutu
            eslesme = TARIH_DESENI.search(kutu.get_text(" "))
            if eslesme:
                ay = AYLAR_EN[eslesme.group(1)]
                tarih = (int(eslesme.group(3)), ay, int(eslesme.group(2)))
                break
        if tarih is None:
            continue

        # Açıklama: kutudaki, başlıktan farklı en uzun bağlantı metni (kısa olanlar kategori adıdır).
        aciklama = ""
        for link in kutu.find_all("a"):
            metin = temizle(link.get_text(" "))
            if metin != baslik and len(metin) > 30 and len(metin) > len(aciklama):
                aciklama = metin

        gorulen_adresler.add(adres)
        haberler.append({"adres": adres, "baslik": baslik, "aciklama": aciklama, "tarih": tarih})

    haberler.sort(key=lambda h: h["tarih"], reverse=True)  # en yeni önce
    return haberler


def tarayici_ile_indir():
    """Sayfayı gerçek bir tarayıcıyla açar (sayfa haberleri sonradan yüklüyorsa bu gerekir)."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            tarayici = p.chromium.launch()
        except Exception:
            tarayici_kur()
            tarayici = p.chromium.launch()
        sayfa = tarayici.new_page(viewport={"width": 1280, "height": 1600})
        sayfa.goto(ADRES, wait_until="networkidle", timeout=60000)
        try:
            sayfa.wait_for_selector("h3 a", timeout=15000)
        except Exception:
            pass
        html_metni = sayfa.content()
        tarayici.close()
    return html_metni


def tani_yaz(kaynaklar):
    """Haberler okunamazsa, sayfanın yapısını anlamak için data/tani klasörüne not yazar."""
    TANI_KLASORU.mkdir(parents=True, exist_ok=True)
    satirlar = []
    for ad, metin in kaynaklar.items():
        if not metin:
            satirlar.append(f"[{ad}] boş veya alınamadı")
            continue
        soup = BeautifulSoup(metin, "html.parser")
        h3ler = soup.find_all("h3")
        baglantili = [h for h in h3ler if h.find("a", href=True)]
        tarih_sayisi = len(TARIH_DESENI.findall(soup.get_text(" ")))
        sayfa_basligi = soup.title.get_text(strip=True) if soup.title else None
        satirlar.append(
            f"[{ad}] uzunluk={len(metin)} sayfa_basligi={sayfa_basligi!r} h3={len(h3ler)} "
            f"baglantili_h3={len(baglantili)} tarih_sayisi={tarih_sayisi} "
            f"next_data={'__NEXT_DATA__' in metin}"
        )
        satirlar.append(f"[{ad}] sayfa_metni_ilk_400: " + temizle(soup.get_text(" "))[:400])
        for sira, baslik in enumerate(baglantili[:3], start=1):
            kutu = baslik
            for _ in range(3):
                if kutu.parent is not None:
                    kutu = kutu.parent
            satirlar.append(f"[{ad}] ornek{sira} (h3 ve 3 üst kutusu):\n" + kutu.prettify()[:3000])
        (TANI_KLASORU / f"{ad}_sayfa.html").write_text(metin[:400000], encoding="utf-8")
    (TANI_KLASORU / "ozet.txt").write_text("\n".join(satirlar) + "\n", encoding="utf-8")


def haberleri_oku():
    ham = sayfayi_indir()
    haberler = haberleri_ayikla(ham)
    if len(haberler) >= EN_AZ_HABER:
        return haberler

    print(f"Düz indirmede {len(haberler)} haber bulundu, tarayıcıyla deneniyor...")
    try:
        tarayici_html = tarayici_ile_indir()
    except Exception as hata:
        print("Tarayıcıyla indirme başarısız:", hata)
        tarayici_html = ""
    haberler = haberleri_ayikla(tarayici_html) if tarayici_html else []
    if len(haberler) >= EN_AZ_HABER:
        print("Haberler tarayıcıyla okundu.")
        return haberler

    tani_yaz({"ham": ham, "tarayici": tarayici_html})
    raise SystemExit(
        f"HATA: Sayfadan yalnızca {len(haberler)} haber okunabildi. "
        "Sayfa yapısı değişmiş olabilir, bot güvenlik için durduruldu. "
        "Sayfa yapısının notu data/tani klasörüne yazıldı."
    )


def turkce_tarih(tarih):
    yil, ay, gun = tarih
    return f"{gun} {AYLAR_TR[ay - 1]} {yil}"


def tarayici_kur():
    print("Tarayıcı kuruluyor (ilk resimde bir kez gerekir)...")
    subprocess.run([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"], check=True)


def gorsel_uret(haber, yol):
    from playwright.sync_api import sync_playwright

    veri = {
        "baslik": haber["baslik"],
        "aciklama": haber["aciklama"],
        "tarih": turkce_tarih(haber["tarih"]),
    }
    yol.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        try:
            tarayici = p.chromium.launch()
        except Exception:
            tarayici_kur()
            tarayici = p.chromium.launch()
        sayfa = tarayici.new_page(viewport={"width": 1080, "height": 1350})
        sayfa.goto(SABLON.resolve().as_uri())
        sayfa.evaluate("v => doldur(v)", veri)
        sayfa.wait_for_function("window.__hazir === true")
        sayfa.locator("#post").screenshot(path=str(yol), type="jpeg", quality=92)
        tarayici.close()


def durumu_oku():
    if not DURUM_DOSYASI.exists():
        return []
    try:
        return list(json.loads(DURUM_DOSYASI.read_text(encoding="utf-8"))["gorulenler"])
    except (ValueError, KeyError, TypeError):
        # Bozuk dosyayı sessizce sıfırlamak eski haberlerin yeniden işlenmesine yol açardı.
        raise SystemExit("HATA: data/paylasilan.json okunamadı veya bozuk. Bot durduruldu.")


def durumu_kaydet(adresler):
    DURUM_DOSYASI.parent.mkdir(parents=True, exist_ok=True)
    DURUM_DOSYASI.write_text(
        json.dumps({"gorulenler": sorted(set(adresler))}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def ay_damgasi_yaz():
    """Ayda bir küçük bir değişiklik yazar; depo uzun süre hareketsiz kalmasın diye."""
    simdi = time.strftime("%Y-%m", time.gmtime())
    eski = AY_DOSYASI.read_text(encoding="utf-8").strip() if AY_DOSYASI.exists() else ""
    if eski != simdi:
        AY_DOSYASI.parent.mkdir(parents=True, exist_ok=True)
        AY_DOSYASI.write_text(simdi + "\n", encoding="utf-8")


def main():
    deneme = os.environ.get("DENEME", "hayir").strip().lower() == "evet"

    haberler = haberleri_oku()
    print(f"Sayfadan {len(haberler)} haber okundu.")

    if deneme:
        en_yeni = haberler[0]
        yol = GORSEL_KLASORU / "deneme.jpg"
        gorsel_uret(en_yeni, yol)
        print("DENEME: en yeni haber:", en_yeni["baslik"])
        print("DENEME: açıklama var mı:", "evet" if en_yeni["aciklama"] else "hayır")
        print("DENEME: resim:", yol.relative_to(KOK))
        return

    gorulenler = durumu_oku()
    sayfadakiler = [h["adres"] for h in haberler]

    if not gorulenler:
        durumu_kaydet(sayfadakiler)
        ay_damgasi_yaz()
        print(f"İLK KURULUM: {len(sayfadakiler)} mevcut haber 'görüldü' olarak işaretlendi. Resim üretilmedi.")
        return

    yeniler = [h for h in haberler if h["adres"] not in set(gorulenler)]
    if not yeniler:
        print("Yeni haber yok.")
    else:
        print(f"{len(yeniler)} yeni haber bulundu.")
        islenecek = sorted(yeniler, key=lambda h: h["tarih"])[-EN_FAZLA_YENI:]  # en yeniler, eskiden yeniye
        for haber in islenecek:
            parca = haber["adres"].rstrip("/").split("/")[-1]
            parca = re.sub(r"[^a-z0-9-]", "", parca.lower())[:60] or "haber"
            ad = "{:04d}-{:02d}-{:02d}-{}.jpg".format(*haber["tarih"], parca)
            gorsel_uret(haber, GORSEL_KLASORU / ad)
            print("Resim üretildi:", ad, "|", haber["baslik"])

    durumu_kaydet(gorulenler + sayfadakiler)
    ay_damgasi_yaz()


if __name__ == "__main__":
    main()
