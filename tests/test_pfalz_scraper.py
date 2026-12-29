import unittest

from scrapers.base import build_course_title, normalize_trade
from scrapers.hwk_pfalz import parse_pfalz_title


class PfalzTitleParsingTests(unittest.TestCase):
    def test_kraftfahrzeugtechniker_typo_title_maps_to_kfz_techniker(self):
        parts, trade = parse_pfalz_title(
            "Meistervorbereitung im Kraftfahrzeugtechniker-Handerk - Teil II"
        )
        self.assertEqual(parts, [2])
        self.assertEqual(trade, "Kfz.-Techniker")
        self.assertEqual(build_course_title(trade, parts), "Kfz.-Techniker (Teil II)")
        self.assertEqual(normalize_trade(trade), ("kfz-techniker", "Kfz.-Techniker"))

    def test_kfz_techniker_title_variants(self):
        for raw_title in (
            "Meistervorbereitung im Kraftfahrzeugtechniker-Handwerk - Teil II",
            "Meistervorbereitung Kraftfahrzeugtechniker Teil II",
            "Meistervorbereitung Kraftfahrzeugtechnik Teil II",
            "Meistervorbereitung im KFZ-Techniker-Handwerk - Teil II",
            "Meistervorbereitung im Kfz.-Techniker-Handwerk - Teil II",
        ):
            with self.subTest(raw_title=raw_title):
                self.assertEqual(parse_pfalz_title(raw_title), ([2], "Kfz.-Techniker"))

    def test_other_handwerk_title_keeps_its_trade(self):
        self.assertEqual(
            parse_pfalz_title(
                "Meistervorbereitung im Installateur und Heizungsbauer-Handwerk - Teil II"
            ),
            ([2], "Installateur- und Heizungsbauer"),
        )
        self.assertEqual(
            parse_pfalz_title("Meistervorbereitung im Kfz-Mechaniker-Handwerk - Teil II"),
            ([2], "Kfz-Mechaniker"),
        )

    def test_generic_parts_title_has_no_trade(self):
        self.assertEqual(parse_pfalz_title("Meistervorbereitung Teile III - IV"), ([3, 4], None))


if __name__ == "__main__":
    unittest.main()
