"""Sahte ECMWF istemcisiyle arşivleyicinin uçtan uca testi (ağ gerektirmez)."""
import datetime as dt
import tempfile
from pathlib import Path

import numpy as np
import eccodes
import xarray as xr

import ecmwf_arsiv as A

EKSIK_PARAM = {"ptype", "sf"}           # sunucuda yokmuş gibi davran
SILINMIS_ONCESI = dt.datetime(2026, 11, 25, 18)  # bundan eski koşular "silinmiş"
PARAM_ID = {"2t": 167, "2d": 168, "10u": 165, "10v": 166, "10fg": 49, "tp": 228, "msl": 151, "skt": 235}


def sahte_grib(target, date, time, type, step, param, n_uye=3):
    with open(target, "wb") as f:
        uyeler = [0] if type in ("fc", "cf") else range(1, n_uye + 1)
        for uye in uyeler:
            for s in step:
                h = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
                eccodes.codes_set(h, "gridType", "regular_ll")
                eccodes.codes_set(h, "Ni", 360); eccodes.codes_set(h, "Nj", 181)
                eccodes.codes_set(h, "latitudeOfFirstGridPointInDegrees", 90.0)
                eccodes.codes_set(h, "longitudeOfFirstGridPointInDegrees", -180.0)
                eccodes.codes_set(h, "latitudeOfLastGridPointInDegrees", -90.0)
                eccodes.codes_set(h, "longitudeOfLastGridPointInDegrees", 179.0)
                eccodes.codes_set(h, "iDirectionIncrementInDegrees", 1.0)
                eccodes.codes_set(h, "jDirectionIncrementInDegrees", 1.0)
                eccodes.codes_set(h, "dataDate", int(date.replace("-", "")))
                eccodes.codes_set(h, "dataTime", time * 100)
                eccodes.codes_set(h, "paramId", PARAM_ID[param])
                if type in ("cf", "pf"):
                    eccodes.codes_set(h, "productDefinitionTemplateNumber", 1)
                    eccodes.codes_set(h, "typeOfEnsembleForecast", 3 if type == "pf" else 1)
                    eccodes.codes_set(h, "perturbationNumber", uye)
                eccodes.codes_set(h, "stepUnits", 1)
                eccodes.codes_set(h, "forecastTime", s)
                lat = np.linspace(90, -90, 181)[:, None]
                lon = np.linspace(-180, 179, 360)[None, :]
                vals = (lat + lon / 10 + s + uye).astype(float).ravel()  # tanınabilir desen
                eccodes.codes_set_values(h, vals)
                eccodes.codes_write(h, f)
                eccodes.codes_release(h)


class SahteClient:
    def __init__(self):
        self.cagri = 0

    def retrieve(self, date, time, stream, type, step, param, target):
        self.cagri += 1
        kosu = dt.datetime.strptime(date, "%Y-%m-%d").replace(hour=time)
        if kosu < SILINMIS_ONCESI:
            raise RuntimeError("404 Not Found")
        if param in EKSIK_PARAM:
            raise ValueError(f"Cannot find index entries for param={param}")
        sahte_grib(target, date, time, type, step[:4], param)  # hız için 4 adım


def test():
    # Hız için ürünleri küçült
    A.URUNLER[0].adimlar = [0, 3, 6, 9]
    A.URUNLER[1].adimlar = [0, 6, 12, 18]
    simdi = dt.datetime(2026, 11, 27, 13, 0, tzinfo=dt.timezone.utc)
    with tempfile.TemporaryDirectory() as tmp:
        arsiv = Path(tmp) / "ARSIV"
        istemciler = {}
        fab = lambda u: istemciler.setdefault(u.ad, SahteClient())

        son = A.calistir(Path(tmp) / "SON", simdi=simdi, client_fabrikasi=fab, sadece_son=True)
        print("Sadece son:", son)
        assert son.get("tamam", 0) == 3, son  # hres fc + ens cf + ens pf
        kuru = A.calistir(arsiv, kuru=True, simdi=simdi, client_fabrikasi=fab)
        print("Kuru çalışma:", kuru)

        oz1 = A.calistir(arsiv, simdi=simdi, client_fabrikasi=fab)
        print("1. çalışma:", oz1)
        oz2 = A.calistir(arsiv, simdi=simdi, client_fabrikasi=fab)
        print("2. çalışma (telafi/tekrar):", oz2)
        assert oz2.get("tamam", 0) == 0 and oz2.get("bulunamadi", 0) > 0, "İkinci çalışmada tekrar indirme olmamalı"

        dosyalar = sorted(arsiv.rglob("*.nc"))
        print(f"{len(dosyalar)} NetCDF dosyası:")
        for d in dosyalar[:3]:
            print("  ", d.relative_to(arsiv), d.stat().st_size // 1024, "KB")

        hres = xr.open_dataset([d for d in dosyalar if "hres" in d.name][0])
        print("\nHRES değişkenler:", list(hres.data_vars), "boyutlar:", dict(hres.sizes))
        assert hres.latitude.min() >= 35.5 and hres.latitude.max() <= 42.5
        assert hres.longitude.min() >= 25.5 and hres.longitude.max() <= 45.0
        assert "ptype" not in hres.data_vars
        # Desen kontrolü: değer = lat + lon/10 + adım
        v = hres["t2m"].isel(step=1).sel(latitude=40, longitude=30).item()
        assert abs(v - (40 + 3 + 3)) < 1e-3, v
        print("HRES kırpma ve değer kontrolü: OK", hres.attrs["lisans"])

        ens = xr.open_dataset([d for d in dosyalar if "ens_pf" in d.name][0])
        print("ENS pf boyutlar:", dict(ens.sizes))
        assert ens.longitude.min() >= 28.5 and ens.longitude.max() <= 33.5
        assert ens.sizes.get("number", 1) == 3

        kayit = (arsiv / "kayit.csv").read_text(encoding="utf-8").splitlines()
        print("\nkayit.csv:", len(kayit) - 1, "satır; örnek:")
        print("  ", kayit[0]); print("  ", kayit[-1])
        print("Bulunamadı satırı var mı:", any("bulunamadi" in k for k in kayit))
    # --mevcut: Release'te olan dosya yeniden indirilmemeli
    with tempfile.TemporaryDirectory() as tmp2:
        A.MEVCUT.clear(); A.MEVCUT.add("hres_fc_turkiye_2026112600.nc")
        oz = A.calistir(Path(tmp2), kuru=True, simdi=simdi, client_fabrikasi=lambda u: SahteClient(), urunler=["hres"])
        print("MEVCUT ile kuru:", oz); assert oz.get("zaten_var") == 1
        A.MEVCUT.clear()
    with tempfile.TemporaryDirectory() as tmp3:
        oz = A.calistir(Path(tmp3), simdi=simdi, client_fabrikasi=lambda u: SahteClient(), urunler=["hres"], en_fazla=2)
        print("en_fazla=2:", oz); assert oz.get("tamam") == 2
    print("\nTÜM TESTLER GEÇTİ")


if __name__ == "__main__":
    test()
