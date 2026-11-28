# uray-veri-arsivi

URAY projesinin **ECMWF açık veri tahmin arşivi**. ECMWF açık veri sunucusu yalnızca son ~2–3 günü tutar. Geriye dönük tahmin testleri (ör. "Bolu Dağı kapanmasını 48 saat önceden ne kadar iyi tahmin ederdik?") için koşular burada saklanır.

## Ne arşivleniyor?
| Ürün | Model | Alan | Koşular | Ufuk | Parametreler |
|---|---|---|---|---|---|
| `hres` | ECMWF IFS deterministik, 0,25° | Türkiye (35,5–42,5K, 25,5–45D) | 00/06/12/18 UTC | 0–90 saat 3 saatlik, 96–144 saat 6 saatlik | 2t, 2d, 10u, 10v, 10fg, tp, msl, skt, ptype, sf (sunucuda olmayanlar atlanır) |
| `ens` | ECMWF IFS ansambl (kontrol + 50 üye) | Bolu Dağı koridoru (40–41,5K, 28,5–33,5D) | 00 UTC | 0–72 saat 6 saatlik | 2t, 10u, 10v, 10fg, tp |

- **Dosyalar:** Her ay için bir GitHub Release (`arsiv-YYYY-MM`), dosyalar sıkıştırılmış NetCDF.
- **Kayıt:** Her koşunun durumu `kayit/kayit.csv` dosyasında (tamam / bulunamadı / hata, atlanan parametreler, boyut).
- **Zamanlama:** GitHub Actions günde 4 kez çalışır, son ~60 saatte eksik kalan koşuları telafi eder.

## Lisans ve atıf
Bu veri **Contains modified ECMWF Open Data** — [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Kaynak: [ECMWF Open Data](https://www.ecmwf.int/en/forecasts/datasets/open-data). Kırpma ve biçim dönüşümü dışında değişiklik yapılmamıştır.

## Yerelde test
```bash
pip install -r requirements.txt
python test_arsiv.py                      # ağsız uçtan uca test
python ecmwf_arsiv.py --urun hres --sadece-son -v
```
