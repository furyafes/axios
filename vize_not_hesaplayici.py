#!/usr/bin/env python3
"""
Vize sınav notu hesaplayıcı (CLI)

Özellikler:
- İnteraktif mod: tek bir öğrenci için toplam puandan ya da soru bazında hesaplama
- CSV toplu mod: bir CSV dosyasındaki öğrenci puanlarından toplam vize puanı, yüzde ve (opsiyonel) harf notu üretir
- En düşük N soruyu düşme (drop lowest) desteği
- Varsayılan toplam sınav puanı 100 kabul edilir (CSV modunda --total-max ile değiştirin)
- Harf notu isteğe bağlıdır ve varsayılan TR ölçeği kullanılır; özelleştirmek için JSON ölçeği verilebilir

Kullanım örnekleri:
- İnteraktif:  python vize_not_hesaplayici.py
- CSV giriş:   python vize_not_hesaplayici.py --input notlar.csv --output vize_sonuclari.csv --total-max 100 --id-column ogrenci_no
- Yardım:      python vize_not_hesaplayici.py --help

CSV beklentisi:
- Varsayılan olarak kimlik sütunu olarak (sırayla) şu isimlerden biri aranır: id, ogrenci_no, student_id, no
- Aksi halde ilk metinsel sütun kimlik kabul edilir; kalan sayısal sütunlar soru puanlarıdır
- Belirlemek için --columns kullanabilirsiniz (örn. --columns q1,q2,q3)

Ölçek JSON formatı (örnek):
{
  "scale": [
    {"min": 90, "letter": "AA"},
    {"min": 85, "letter": "BA"},
    {"min": 80, "letter": "BB"},
    {"min": 75, "letter": "CB"},
    {"min": 70, "letter": "CC"},
    {"min": 65, "letter": "DC"},
    {"min": 60, "letter": "DD"},
    {"min": 50, "letter": "FD"},
    {"min": 0,  "letter": "FF"}
  ]
}
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


DEFAULT_TOTAL_MAX_POINTS: float = 100.0

DEFAULT_TR_LETTER_SCALE: List[Tuple[float, str]] = [
    (90.0, "AA"),
    (85.0, "BA"),
    (80.0, "BB"),
    (75.0, "CB"),
    (70.0, "CC"),
    (65.0, "DC"),
    (60.0, "DD"),
    (50.0, "FD"),
    (0.0,  "FF"),
]


def parse_number(text: str) -> Optional[float]:
    """Metin içinden sayıyı (virgül veya nokta) parse eder. Başarısızsa None döner."""
    if text is None:
        return None
    t = str(text).strip()
    if not t:
        return None
    # TR sayılarında virgül ondalık ayırıcı olabilir
    t = t.replace("%", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def format_percentage(value: float) -> str:
    return f"{value:.2f}%"


def determine_letter_grade(percentage: float, scale: Optional[List[Tuple[float, str]]] = None) -> str:
    """Yüzde -> harf notu. Ölçek min yüzde eşiklerine göre DESC sırada okunur."""
    scale_to_use = scale or DEFAULT_TR_LETTER_SCALE
    for min_percent, letter in scale_to_use:
        if percentage >= min_percent:
            return letter
    # Emniyet: her hâlükârda FF
    return scale_to_use[-1][1] if scale_to_use else "FF"


def load_letter_scale_from_json(path: str) -> List[Tuple[float, str]]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("scale")
    if not isinstance(items, list):
        raise ValueError("Geçersiz ölçek dosyası: 'scale' listesi bulunamadı")
    parsed: List[Tuple[float, str]] = []
    for item in items:
        if not isinstance(item, dict) or "min" not in item or "letter" not in item:
            raise ValueError("Geçersiz ölçek girişi; {'min': <yüzde>, 'letter': <harf>} beklenir")
        min_val = float(item["min"])  # ValueError propagate edebilir
        letter = str(item["letter"]).strip()
        parsed.append((min_val, letter))
    # Büyükten küçüğe sırala
    parsed.sort(key=lambda x: x[0], reverse=True)
    return parsed


def drop_lowest_scores(scores: Sequence[float], num_to_drop: int) -> List[float]:
    if num_to_drop <= 0:
        return list(scores)
    if num_to_drop >= len(scores):
        return []
    sorted_scores = sorted(scores)
    remaining = sorted_scores[num_to_drop:]
    return remaining


def guess_id_and_score_columns(rows: List[Dict[str, str]], columns_arg: Optional[List[str]]) -> Tuple[Optional[str], List[str]]:
    if not rows:
        return None, []

    header = list(rows[0].keys())

    if columns_arg:
        # Kullanıcı belirttiyse doğrudan kullan
        score_columns = [c for c in columns_arg if c in header]
        # ID için mantıklı bir sütun kalırsa onu seç
        candidate_ids = [
            "id", "ogrenci_no", "student_id", "no", "ogrenci", "student"
        ]
        id_col = None
        for cand in candidate_ids:
            if cand in header and cand not in score_columns:
                id_col = cand
                break
        return id_col, score_columns

    # Otomatik kestirim
    canonical_id_candidates = ["id", "ogrenci_no", "student_id", "no"]
    id_column: Optional[str] = None
    for cand in canonical_id_candidates:
        if cand in header:
            id_column = cand
            break

    # Sayısal sütunları skor olarak topla (ID haricinde)
    numeric_columns: List[str] = []
    for col in header:
        if col == id_column:
            continue
        # Birkaç satıra bakarak sayısal olup olmadığına karar ver
        numeric_like = True
        for r in rows[: min(10, len(rows))]:
            val = r.get(col, "").strip()
            if val == "":
                continue
            if parse_number(val) is None:
                numeric_like = False
                break
        if numeric_like:
            numeric_columns.append(col)

    # Eğer ID bulunamadıysa, numeric olmayan ilk sütunu ID varsay
    if id_column is None:
        for col in header:
            if col not in numeric_columns:
                id_column = col
                break

    # Eğer hâlâ yoksa, None bırak
    return id_column, numeric_columns


def read_csv_rows(path: str) -> List[Dict[str, str]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return [dict(row) for row in reader]


def write_csv_rows(path: str, rows: List[Dict[str, object]], fieldnames: Sequence[str]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def calculate_percentage_from_scores(
    scores: Sequence[float],
    total_max_points: float,
    drop_lowest: int = 0,
) -> Tuple[float, float]:
    """Verilen soru puanlarıyla toplam ve yüzdeyi hesaplar.

    Dönüş: (toplam_puan, yüzde)
    """
    usable_scores = drop_lowest_scores(scores, drop_lowest)
    earned_total = sum(usable_scores)
    if total_max_points <= 0:
        raise ValueError("Toplam sınav puanı 0'dan büyük olmalıdır")
    percentage = (earned_total / total_max_points) * 100.0
    return earned_total, percentage


def interactive_mode(total_max_default: float, letter_scale: Optional[List[Tuple[float, str]]]) -> int:
    print("Vize Not Hesaplayıcı (İnteraktif)\n")

    def prompt_yes_no(prompt: str, default_yes: bool = True) -> bool:
        suffix = "[E/e]" if default_yes else "[H/h]"
        ans = input(f"{prompt} {suffix}: ").strip().lower()
        if not ans:
            return default_yes
        return ans in ("e", "evet", "y", "yes")

    use_total_only = prompt_yes_no("Toplam puandan hesaplamak ister misiniz?", default_yes=True)

    if use_total_only:
        total_max_text = input(f"Toplam sınav puanı (varsayılan {int(total_max_default)}): ").strip()
        total_max = parse_number(total_max_text) if total_max_text else total_max_default
        if not total_max or total_max <= 0:
            print("Hata: geçerli bir toplam sınav puanı girilmedi.")
            return 2
        earned_text = input("Öğrencinin aldığı toplam puan: ").strip()
        earned_total = parse_number(earned_text)
        if earned_total is None or earned_total < 0:
            print("Hata: geçerli bir puan girilmedi.")
            return 2
        percentage = (earned_total / total_max) * 100.0
        show_letter = prompt_yes_no("Harf notu gösterilsin mi?", default_yes=True)
        print("\nSonuçlar:")
        print(f"Toplam: {earned_total:.2f} / {total_max:.2f}")
        print(f"Yüzde:  {format_percentage(percentage)}")
        if show_letter:
            letter = determine_letter_grade(percentage, letter_scale)
            print(f"Harf:   {letter}")
        return 0

    # Soru bazında
    count_text = input("Soru sayısı: ").strip()
    num_questions = int(parse_number(count_text) or 0)
    if num_questions <= 0:
        print("Hata: soru sayısı geçersiz.")
        return 2

    scores: List[float] = []
    for i in range(1, num_questions + 1):
        while True:
            val = input(f"Soru {i} puanı (boş geçmek için Enter): ").strip()
            if val == "":
                scores.append(0.0)
                break
            parsed = parse_number(val)
            if parsed is None or parsed < 0:
                print("Geçersiz değer, tekrar deneyin.")
                continue
            scores.append(parsed)
            break

    drop_text = input("En düşük kaç soru düşülsün? (varsayılan 0): ").strip()
    drop_lowest = int(parse_number(drop_text) or 0)

    total_max_text = input(f"Toplam sınav puanı (varsayılan {int(total_max_default)}): ").strip()
    total_max = parse_number(total_max_text) if total_max_text else total_max_default
    if not total_max or total_max <= 0:
        print("Hata: geçerli bir toplam sınav puanı girilmedi.")
        return 2

    earned_total, percentage = calculate_percentage_from_scores(
        scores, total_max_points=total_max, drop_lowest=drop_lowest
    )

    show_letter = prompt_yes_no("Harf notu gösterilsin mi?", default_yes=True)

    print("\nSonuçlar:")
    print(f"Toplam: {earned_total:.2f} / {total_max:.2f}")
    print(f"Yüzde:  {format_percentage(percentage)}")
    if show_letter:
        letter = determine_letter_grade(percentage, letter_scale)
        print(f"Harf:   {letter}")
    return 0


def batch_csv_mode(
    input_path: str,
    output_path: Optional[str],
    total_max_points: float,
    id_column_arg: Optional[str],
    columns_arg: Optional[List[str]],
    drop_lowest: int,
    include_letter: bool,
    letter_scale: Optional[List[Tuple[float, str]]],
) -> int:
    if not os.path.exists(input_path):
        print(f"Hata: Girdi dosyası bulunamadı: {input_path}")
        return 2

    rows = read_csv_rows(input_path)
    if not rows:
        print("Uyarı: Girdi dosyası boş, işlem yapılmadı.")
        return 0

    id_column, score_columns = guess_id_and_score_columns(rows, columns_arg)

    if id_column_arg:
        id_column = id_column_arg
        if id_column not in rows[0]:
            print(f"Uyarı: '{id_column}' sütunu bulunamadı; kimlik sütunu None olarak işlem yapılacak.")
            id_column = None

    if columns_arg:
        score_columns = [c for c in columns_arg if c in rows[0]]
        missing = [c for c in columns_arg if c not in rows[0]]
        if missing:
            print(f"Uyarı: Eksik skor sütunları yok sayıldı: {', '.join(missing)}")

    if not score_columns:
        print("Hata: Skor sütunu tespit edilemedi. --columns ile belirtmeyi deneyin.")
        return 2

    results: List[Dict[str, object]] = []
    for idx, row in enumerate(rows, start=1):
        # Kimlik değeri
        if id_column is None:
            identity = row.get("id") or row.get("ogrenci_no") or row.get("student_id") or f"row_{idx}"
        else:
            identity = row.get(id_column) or f"row_{idx}"

        # Skorları topla
        scores: List[float] = []
        for col in score_columns:
            val = row.get(col, "").strip()
            num = parse_number(val)
            if num is None:
                num = 0.0
            if num < 0:
                num = 0.0
            scores.append(num)

        earned_total, percentage = calculate_percentage_from_scores(
            scores, total_max_points=total_max_points, drop_lowest=drop_lowest
        )

        result_row: Dict[str, object] = {
            "id": identity,
            "total": round(earned_total, 2),
            "percentage": round(percentage, 2),
        }
        if include_letter:
            result_row["letter"] = determine_letter_grade(percentage, letter_scale)

        results.append(result_row)

    out_fields: List[str] = ["id", "total", "percentage"]
    if include_letter:
        out_fields.append("letter")

    if output_path:
        write_csv_rows(output_path, results, out_fields)
        print(f"Yazıldı: {output_path}  (Kayıt sayısı: {len(results)})")
    else:
        # Stdout'a yaz
        writer = csv.DictWriter(sys.stdout, fieldnames=out_fields)
        writer.writeheader()
        for r in results:
            writer.writerow(r)

    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vize_not_hesaplayici",
        description=(
            "Vize sınavı puanlarını hesaplamak için basit bir araç.\n"
            "- İnteraktif mod: --input olmadan\n"
            "- CSV mod: --input ile CSV dosyası verin"
        ),
    )

    p.add_argument(
        "--input",
        dest="input_path",
        help="CSV girdi dosyası (verilmezse interaktif mod)",
    )
    p.add_argument(
        "--output",
        dest="output_path",
        help="CSV çıktı dosyası (verilmezse sonuçlar stdout'a yazılır)",
    )
    p.add_argument(
        "--total-max",
        dest="total_max",
        type=float,
        default=DEFAULT_TOTAL_MAX_POINTS,
        help=f"Toplam sınav puanı (varsayılan {int(DEFAULT_TOTAL_MAX_POINTS)})",
    )
    p.add_argument(
        "--id-column",
        dest="id_column",
        help="CSV'de kimlik sütunu adı (örn. ogrenci_no)",
    )
    p.add_argument(
        "--columns",
        dest="columns",
        help="Skor sütunları virgülle ayrılmış liste (örn. q1,q2,q3)",
    )
    p.add_argument(
        "--drop-lowest",
        dest="drop_lowest",
        type=int,
        default=0,
        help="En düşük N soru puanını düş (varsayılan 0)",
    )
    p.add_argument(
        "--no-letter",
        dest="no_letter",
        action="store_true",
        help="Harf notunu hesaplama/gösterme",
    )
    p.add_argument(
        "--scale",
        dest="scale_json",
        help="Harf notu ölçeği JSON dosyası (opsiyonel)",
    )

    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    letter_scale: Optional[List[Tuple[float, str]]] = None
    if not args.no_letter:
        if args.scale_json:
            try:
                letter_scale = load_letter_scale_from_json(args.scale_json)
            except Exception as exc:  # noqa: BLE001
                print(f"Uyarı: Ölçek yüklenemedi ({exc}); varsayılan ölçek kullanılacak.")
                letter_scale = DEFAULT_TR_LETTER_SCALE
        else:
            letter_scale = DEFAULT_TR_LETTER_SCALE

    # CSV mod
    if args.input_path:
        columns_arg: Optional[List[str]] = None
        if args.columns:
            columns_arg = [c.strip() for c in args.columns.split(',') if c.strip()]
        return batch_csv_mode(
            input_path=args.input_path,
            output_path=args.output_path,
            total_max_points=args.total_max,
            id_column_arg=args.id_column,
            columns_arg=columns_arg,
            drop_lowest=args.drop_lowest,
            include_letter=(not args.no_letter),
            letter_scale=letter_scale,
        )

    # İnteraktif mod
    try:
        return interactive_mode(
            total_max_default=args.total_max,
            letter_scale=letter_scale,
        )
    except KeyboardInterrupt:
        print("\nİptal edildi.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
