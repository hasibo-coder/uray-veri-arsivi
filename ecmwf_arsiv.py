"""
URAY – ECMWF Açık Veri Arşivleyici (MVP-0, adım 1)

Ne yapar
--------
ECMWF açık veri sunucusu yalnızca son ~2-3 günün tahminlerini tutar. Geriye dönük
test (hindcast) için tahminleri bizim arşivlememiz gerekir. Bu betik:

  1. Son ARKA_PENCERE_SAAT içindeki tüm koşulara bakar (HRES: 00/06/12/18Z, ENS: 00/12Z).
  2. Arşivde olmayan koşuları indirir (bilgisayar 1-2 gün kapalı kalsa bile telafi eder).
  3. Alanı kırpar: HRES -> tüm Türkiye, ENS -> Bolu Dağı koridoru (dosyalar küçük kalsın).
  4. Sıkıştırılmış NetCDF olarak kaydeder ve her koşuyu kayit.csv'ye yazar.

Lisans: ECMWF Open Data, CC BY 4.0. Atıf: "Contains modified ECMWF Open Data".

Kullanım
--------
    pip install -r requirements.txt
    python ecmwf_arsiv.py                 # normal çalışma (telafi modu)
    python ecmwf_arsiv.py --kuru          # sadece ne indirileceğini listeler
    python ecmwf_arsiv.py --arsiv D:/URAY_ARSIV
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import logging
import os
import shutil
import sys
import tempfile
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path

# ----------------------------------------------------------------------------
# AYARLAR
# ----------------------------------------------------------------------------

# Bölgeler: (güney, kuzey, batı, doğu) derece
BOLGELER = {
    "turkiye": (35.5, 42.5, 25.5, 45.0),
    # İstanbul–Ankara / Bolu Dağı koridoru (TEM + D-100)
    "bolu_koridoru": (40.0, 41.5, 28.5, 33.5),
}

ARKA_PENCERE_SAAT = 60  # ECMWF ~2-3 gün tuttuğu için 60 saat geriye bak
VARSAYILAN_ARSIV = Path(__file__).resolve().parent / "ARSIV"


@dataclass
class Urun:
    ad: str                 # dosya adında kullanılır
    stream: str             # "oper" (HRES) veya "enfo" (ENS)
    tipler: list[str]       # ["fc"] veya ["cf", "pf"]
    kosular: list[int]      # UTC koşu saatleri
    adimlar: list[int]      # tahmin adımları (saat)
    parametreler: list[str] # ECMWF kısa adları; mevcut olmayanlar atlanır
    bolge: str
    resol: str = "0p25"
    model: str = "ifs"


def _adimlar(bas: int, son: int, ara: int) -> list[int]:
    return list(range(bas, son + 1, ara))


URUNLER = [
    # Deterministik (HRES): Türkiye geneli. 0-90 saat 3'er, 96-144 saat 6'şar saat.
    # Not: 06/18Z koşuları 90 saate kadar gider; fazlası otomatik atlanır.
    Urun(
        ad="hres",
        stream="oper",
        tipler=["fc"],
        kosular=[0, 6, 12, 18],
        adimlar=_adimlar(0, 90, 3) + _adimlar(96, 144, 6),
        parametreler=["2t", "2d", "10u", "10v", "10fg", "tp", "msl", "skt", "ptype", "sf"],
        bolge="turkiye",
    ),
    # Ansambl (ENS): Bolu koridoru, kontrol + 50 üye.
    # DİKKAT: ECMWF alanları küresel gönderir; kırpma indirmeden SONRA yapılır.
    # 50 üye x adım x parametre hızla GB'lara çıkar. Bu yüzden hafif varsayılan:
    # yalnız 00Z, 0-72 saat 6'şar, 5 parametre. İlk gerçek çalışmada hacmi ölçüp genişletin.
    Urun(
        ad="ens",
        stream="enfo",
        tipler=["pf"],  # cf açık veri indeksinde bulunamıyor (28 Kas testi); 50 pf üyesi yeterli
        kosular=[0],
        adimlar=_adimlar(0, 72, 12),
        parametreler=["10fg", "tp", "2t"],
        bolge="bolu_koridoru",
    ),
]

KAYIT_ALANLARI = ["zaman_utc", "urun", "kosu", "tip", "durum", "parametreler", "atlanan", "dosya", "boyut_kb", "sure_sn", "not"]

warnings.filterwarnings("ignore", category=FutureWarning)
log = logging.getLogger("uray.arsiv")

# GitHub Actions'ta: daha önce Release'e yüklenmiş dosya adları (yeniden indirilmez)
MEVCUT: set[str] = set()


# ----------------------------------------------------------------------------
# YARDIMCILAR
# ----------------------------------------------------------------------------

def aday_kosular(simdi: dt.datetime, kosu_saatleri: list[int], pencere_saat: int) -> list[dt.datetime]:
    """Şimdiden geriye pencere içindeki tüm koşu zamanlarını (eskiden yeniye) döndürür."""
    simdi = simdi.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    sonuc = []
    t = simdi
    bitis = simdi - dt.timedelta(hours=pencere_saat)
    while t >= bitis:
        if t.hour in kosu_saatleri:
            sonuc.append(t)
        t -= dt.timedelta(hours=1)
    return sorted(sonuc)


def hedef_dosya(arsiv: Path, urun: Urun, kosu: dt.datetime, tip: str) -> Path:
    return (
        arsiv / "ecmwf" / urun.ad / kosu.strftime("%Y%m%d") / f"{kosu:%H}z"
        / f"{urun.ad}_{tip}_{urun.bolge}_{kosu:%Y%m%d%H}.nc"
    )


def kirp(ds, bolge: tuple[float, float, float, float]):
    """xarray Dataset'i bölgeye kırpar. Boylam 0..360 veya -180..180 olabilir."""
    guney, kuzey, bati, dogu = bolge
    lon = ds["longitude"]
    if float(lon.max()) > 180:
        ds = ds.assign_coords(longitude=(((lon + 180) % 360) - 180)).sortby("longitude")
    lat = ds["latitude"]
    if float(lat[0]) > float(lat[-1]):  # kuzeyden güneye sıralı
        ds = ds.sel(latitude=slice(kuzey, guney))
    else:
        ds = ds.sel(latitude=slice(guney, kuzey))
    return ds.sel(longitude=slice(bati, dogu))


def grib_to_kirpik_dataset(grib_yolu: Path, bolge):
    """GRIB dosyasını (birden çok hiperküp olabilir) okuyup kırpılmış tek Dataset döndürür."""
    import cfgrib
    import xarray as xr

    parcalar = cfgrib.open_datasets(str(grib_yolu), backend_kwargs={"indexpath": ""})
    kirpilmis = []
    for p in parcalar:
        p = kirp(p, bolge)
        # Seviye koordinatları farklı olabilir; çakışmayı önlemek için düşür
        p = p.drop_vars([c for c in ("heightAboveGround", "surface", "meanSea") if c in p.coords], errors="ignore")
        kirpilmis.append(p.load())
    for p in parcalar:
        p.close()
    return xr.merge(kirpilmis, compat="override", join="outer")


def kaydet_netcdf(ds, hedef: Path, meta: dict):
    hedef.parent.mkdir(parents=True, exist_ok=True)
    ds.attrs.update(meta)
    ds.attrs["lisans"] = "CC BY 4.0 - Contains modified ECMWF Open Data"
    kodlama = {v: {"zlib": True, "complevel": 4} for v in ds.data_vars}
    gecici = hedef.with_suffix(".nc.part")
    ds.to_netcdf(gecici, encoding=kodlama)
    os.replace(gecici, hedef)  # yarım dosya kalmasın


def kayit_ekle(arsiv: Path, satir: dict):
    yol = arsiv / "kayit.csv"
    yeni = not yol.exists()
    yol.parent.mkdir(parents=True, exist_ok=True)
    with open(yol, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=KAYIT_ALANLARI)
        if yeni:
            w.writeheader()
        w.writerow({k: satir.get(k, "") for k in KAYIT_ALANLARI})


# ----------------------------------------------------------------------------
# İNDİRME
# ----------------------------------------------------------------------------

def indir_parametre_parametre(client, urun: Urun, kosu: dt.datetime, tip: str, hedef_grib: Path):
    """Parametreleri tek tek dener; sunucuda olmayanları atlar. (indirilen, atlanan) döner."""
    indirilen, atlanan = [], []
    adimlar = urun.adimlar if kosu.hour in (0, 12) else [a for a in urun.adimlar if a <= 90]
    with open(hedef_grib, "wb") as birlesik:
        for prm in urun.parametreler:
            parca = hedef_grib.with_suffix(f".{prm}.grib2")
            try:
                client.retrieve(
                    date=kosu.strftime("%Y-%m-%d"),
                    time=kosu.hour,
                    stream=urun.stream,
                    type=tip,
                    step=adimlar,
                    param=prm,
                    target=str(parca),
                )
                with open(parca, "rb") as f:
                    shutil.copyfileobj(f, birlesik)
                indirilen.append(prm)
            except Exception as e:  # sunucuda yoksa ya da henüz yayımlanmadıysa
                atlanan.append(prm)
                log.warning("  %s %s atlandı: %s: %s", tip, prm, type(e).__name__, str(e)[:200])
            finally:
                if parca.exists():
                    parca.unlink()
    return indirilen, atlanan


def isle_kosu(client, urun: Urun, kosu: dt.datetime, tip: str, arsiv: Path, kuru: bool) -> str:
    hedef = hedef_dosya(arsiv, urun, kosu, tip)
    if hedef.exists() or hedef.name in MEVCUT:
        return "zaten_var"
    if kuru:
        log.info("[KURU] indirilecek: %s", hedef.relative_to(arsiv))
        return "kuru"

    log.info("İndiriliyor: %s %s %s", urun.ad, tip, kosu.strftime("%Y-%m-%d %HZ"))
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="uray_") as tmp:
        grib = Path(tmp) / "veri.grib2"
        indirilen, atlanan = indir_parametre_parametre(client, urun, kosu, tip, grib)
        satir = {
            "zaman_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "urun": urun.ad, "kosu": kosu.strftime("%Y%m%d%H"), "tip": tip,
            "parametreler": " ".join(indirilen), "atlanan": " ".join(atlanan),
            "sure_sn": round(time.monotonic() - t0),
        }
        if not indirilen:
            satir["durum"] = "bulunamadi"
            satir["not"] = "Koşu sunucuda yok (henüz yayımlanmadı veya silindi)"
            kayit_ekle(arsiv, satir)
            log.warning("  Bulunamadı: %s", satir["not"])
            return "bulunamadi"
        try:
            ds = grib_to_kirpik_dataset(grib, BOLGELER[urun.bolge])
            kaydet_netcdf(ds, hedef, {
                "kaynak": f"ECMWF {urun.model.upper()} {urun.stream}/{tip} {urun.resol}",
                "kosu_utc": kosu.isoformat(), "bolge": urun.bolge,
                "bolge_sinirlari_GKBD": str(BOLGELER[urun.bolge]),
                "olusturan": "URAY ecmwf_arsiv.py",
            })
            boyut = hedef.stat().st_size // 1024
            satir.update(durum="tamam", dosya=str(hedef.relative_to(arsiv)), boyut_kb=boyut,
                         sure_sn=round(time.monotonic() - t0))
            kayit_ekle(arsiv, satir)
            log.info("  Kaydedildi (%d KB). Atlanan parametreler: %s", boyut, atlanan or "yok")
            return "tamam"
        except Exception as e:
            satir["durum"] = "hata"
            satir["not"] = f"İşleme hatası: {e}"[:300]
            kayit_ekle(arsiv, satir)
            log.error("  İşleme hatası: %s", e)
            return "hata"


def calistir(arsiv: Path, kuru: bool = False, simdi: dt.datetime | None = None, client_fabrikasi=None,
             urunler: list[str] | None = None, sadece_son: bool = False, en_fazla: int | None = None) -> dict:
    simdi = simdi or dt.datetime.now(dt.timezone.utc)
    if client_fabrikasi is None:
        from ecmwf.opendata import Client

        def client_fabrikasi(u: Urun):
            return Client(source="ecmwf", model=u.model, resol=u.resol)

    ozet: dict[str, int] = {}
    for urun in URUNLER:
        if urunler and urun.ad not in urunler:
            continue
        client = client_fabrikasi(urun)
        # Yayın gecikmesi: koşudan ~7-9 saat sonra tamamlanır. Çok yeni koşuları
        # denemek boşa gider, bir sonraki çalışmada telafi edilir.
        adaylar = aday_kosular(simdi - dt.timedelta(hours=8), urun.kosular, ARKA_PENCERE_SAAT - 8)
        if sadece_son:
            adaylar = list(reversed(adaylar))  # en yeniden eskiye; ilk başarılıda dur
        yeni = 0
        for kosu in adaylar:
            if en_fazla is not None and yeni >= en_fazla:
                log.info("%s: bu çalıştırmada en fazla %d koşu; kalanlar sonraki çalıştırmada.", urun.ad, en_fazla)
                break
            sonuclar = []
            for tip in urun.tipler:
                d = isle_kosu(client, urun, kosu, tip, arsiv, kuru)
                ozet[d] = ozet.get(d, 0) + 1
                sonuclar.append(d)
            if "tamam" in sonuclar:
                yeni += 1
            if sadece_son and any(r in ("tamam", "zaten_var", "kuru") for r in sonuclar):
                break
    return ozet


def main(argv=None):
    ap = argparse.ArgumentParser(description="URAY ECMWF açık veri arşivleyici")
    ap.add_argument("--arsiv", type=Path, default=VARSAYILAN_ARSIV, help="Arşiv klasörü")
    ap.add_argument("--kuru", action="store_true", help="İndirmeden sadece listele")
    ap.add_argument("--urun", nargs="+", choices=[u.ad for u in URUNLER],
                    help="Yalnız bu ürünleri işle (ör. --urun hres)")
    ap.add_argument("--sadece-son", action="store_true",
                    help="Her üründe yalnız mevcut en yeni koşuyu indir (ilk deneme için)")
    ap.add_argument("--en-fazla", type=int, help="Ürün başına bu çalıştırmada indirilecek en fazla koşu sayısı")
    ap.add_argument("--mevcut", type=Path, help="Zaten arşivlenmiş dosya adları (satır başına bir ad)")
    ap.add_argument("-v", "--ayrintili", action="store_true")
    a = ap.parse_args(argv)

    a.arsiv.mkdir(parents=True, exist_ok=True)
    if a.mevcut and a.mevcut.exists():
        MEVCUT.update(x.strip() for x in a.mevcut.read_text(encoding="utf-8").splitlines() if x.strip())
    logging.basicConfig(
        level=logging.DEBUG if a.ayrintili else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(a.arsiv / "arsiv.log", encoding="utf-8")],
    )
    ozet = calistir(a.arsiv, kuru=a.kuru, urunler=a.urun, sadece_son=a.sadece_son, en_fazla=a.en_fazla)
    log.info("Özet: %s", ozet)


if __name__ == "__main__":
    main()
