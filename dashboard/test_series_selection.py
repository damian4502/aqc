"""Tests for individual room/parameter series selection."""

from django.test import SimpleTestCase
import pandas as pd

from dashboard.series_selection import (
    FormulaError,
    combine_aligned,
    encode_diff_entry,
    encode_series_entry,
    evaluate_formula,
    expand_series_pairs,
    formula_label,
    formula_source,
    formula_unit,
    formula_unit_of,
    parse_difference_entries,
    parse_difference_specs,
    parse_formula_text,
    parse_series_entries,
    parse_series_pairs,
    subtract_aligned,
)


class SeriesSelectionTests(SimpleTestCase):
    def test_parse_keeps_known_unique_pairs_in_order(self):
        pairs = parse_series_pairs(
            ["2:5", "bad", "2:5", "9:1", "1:5", "2:99"],
            valid_room_ids={1, 2},
            valid_parameter_ids={5},
        )
        self.assertEqual(pairs, [(2, 5), (1, 5)])

    def test_disabled_token_stays_listed_but_is_not_plotted(self):
        entries = parse_series_entries(
            ["1:5", "2:5:0", "2:5"],
            valid_room_ids={1, 2},
            valid_parameter_ids={5},
        )
        self.assertEqual(entries, [((1, 5), True), ((2, 5), False)])
        self.assertEqual(
            parse_series_pairs(["1:5", "2:5:0"], {1, 2}, {5}),
            [(1, 5)],
        )
        self.assertEqual(encode_series_entry((2, 5), False), "2:5:0")

    def test_disabled_difference_token(self):
        entries = parse_difference_entries(
            ["1:5|2:5|0", "1:5|3:5"],
            valid_room_ids={1, 2, 3},
            valid_parameter_ids={5},
        )
        self.assertEqual(
            entries,
            [
                (("op", "-", (1, 5), (2, 5)), False),
                (("op", "-", (1, 5), (3, 5)), True),
            ],
        )
        self.assertEqual(
            parse_difference_specs(["1:5|2:5|0", "1:5|3:5"], {1, 2, 3}, {5}),
            [("op", "-", (1, 5), (3, 5))],
        )
        self.assertEqual(encode_diff_entry(("op", "-", (1, 5), (2, 5)), False), "1:5|2:5|0")

    def test_expand_unions_cross_product_with_extra_pairs(self):
        pairs = expand_series_pairs(
            room_ids=[1],
            parameter_ids=[10, 11],
            explicit_pairs=[(2, 10), (1, 10)],
        )
        self.assertEqual(pairs, [(1, 10), (1, 11), (2, 10)])

    def test_expand_explicit_only(self):
        pairs = expand_series_pairs([], [], [(3, 7), (4, 8)])
        self.assertEqual(pairs, [(3, 7), (4, 8)])

    def test_parse_difference_skips_same_pair_and_duplicates(self):
        specs = parse_difference_specs(
            ["1:5|2:5", "1:5|2:5", "1:5|1:5", "bad", "3:5|9:5"],
            valid_room_ids={1, 2, 3},
            valid_parameter_ids={5},
        )
        self.assertEqual(specs, [("op", "-", (1, 5), (2, 5))])

    def test_formula_ops_round_trip_and_reject_bad_tokens(self):
        rooms = {1, 2, 3}
        params = {5}
        raw = "1:5|add|2:5|mul|3:5"
        specs = parse_difference_specs(
            [raw, "1:5|sub|2:5", "1:5|nope|2:5", raw],
            rooms,
            params,
        )
        self.assertEqual(
            specs,
            [
                ("op", "*", ("op", "+", (1, 5), (2, 5)), (3, 5)),
                ("op", "-", (1, 5), (2, 5)),
            ],
        )
        self.assertEqual(encode_diff_entry(specs[0]), raw)
        self.assertEqual(encode_diff_entry(specs[1]), "1:5|2:5")
        self.assertEqual(formula_label(["A", "B", "C"], ("-", "*")), "A − B × C")
        self.assertEqual(formula_unit(["°C", "°C", "°C"], ("-",)), "°C")
        self.assertEqual(formula_unit(["°C", "Pa"], ("-",)), "Δ")
        self.assertEqual(formula_unit(["°C", "°C"], ("/",)), "")
        self.assertEqual(formula_unit(["°C", None], ("-",)), "°C")
        self.assertEqual(formula_unit([None, "°C"], ("*",)), "°C")
        self.assertEqual(formula_unit(["°C", "°C"], ("*",)), "")

    def test_constant_term_round_trip(self):
        rooms = {1, 2}
        params = {5}
        raw = "1:5|sub|n:21.5"
        specs = parse_difference_specs(
            [raw, "n:100|div|2:5", "n:1|add|n:2", "1:5|sub|n:nope", raw + "|0"],
            rooms,
            params,
        )
        self.assertEqual(
            specs,
            [
                ("op", "-", (1, 5), ("n", 21.5)),
                ("op", "/", ("n", 100.0), (2, 5)),
            ],
        )
        self.assertEqual(encode_diff_entry(specs[0]), raw)
        self.assertEqual(encode_diff_entry(specs[1]), "n:100|div|2:5")
        disabled = parse_difference_entries([raw + "|0"], rooms, params)
        self.assertEqual(disabled[0][1], False)

    def test_combine_with_constant(self):
        index = pd.date_range("2026-01-01", periods=2, freq="h")
        series = pd.Series([23.5, 20.0], index=index)
        lowered = combine_aligned([series, 2.5], ("-",))
        self.assertEqual(float(lowered.iloc[0]), 21.0)
        self.assertEqual(float(lowered.iloc[1]), 17.5)
        offset = combine_aligned([100, series], ("-",))
        self.assertEqual(float(offset.iloc[0]), 76.5)
        scaled = combine_aligned([series, 2], ("/",))
        self.assertEqual(float(scaled.iloc[1]), 10.0)
        other = pd.Series([1.5], index=pd.to_datetime(["2026-01-01 00:01"]))
        aligned = combine_aligned([series.iloc[:1], other, 2], ("-", "/"), tolerance="2min")
        self.assertEqual(len(aligned), 1)
        self.assertEqual(float(aligned.iloc[0]), (23.5 - 1.5) / 2)

    def test_subtract_shared_index(self):
        index = pd.date_range("2026-01-01", periods=3, freq="h")
        left = pd.Series([10.0, 12.0, 15.0], index=index)
        right = pd.Series([1.0, None, 4.0], index=index)
        diff = subtract_aligned(left, right)
        self.assertEqual(float(diff.iloc[0]), 9.0)
        self.assertTrue(pd.isna(diff.iloc[1]))
        self.assertEqual(float(diff.iloc[2]), 11.0)

    def test_subtract_nearest_within_tolerance(self):
        left = pd.Series([10.0], index=pd.to_datetime(["2026-01-01 00:00"]))
        right = pd.Series([3.0], index=pd.to_datetime(["2026-01-01 00:01"]))
        diff = subtract_aligned(left, right, tolerance="2min")
        self.assertEqual(len(diff), 1)
        self.assertEqual(float(diff.iloc[0]), 7.0)
        far = subtract_aligned(left, right, tolerance="30s")
        self.assertTrue(far.dropna().empty)

    def test_combine_left_to_right_and_divide_by_zero(self):
        index = pd.date_range("2026-01-01", periods=2, freq="h")
        first = pd.Series([10.0, 8.0], index=index)
        second = pd.Series([2.0, 0.0], index=index)
        third = pd.Series([3.0, 4.0], index=index)
        values = combine_aligned([first, second, third], ("/", "+"))
        self.assertEqual(float(values.iloc[0]), 8.0)
        self.assertTrue(pd.isna(values.iloc[1]))

    def test_combine_three_terms_nearest(self):
        base = pd.Series([10.0], index=pd.to_datetime(["2026-01-01 00:00"]))
        second = pd.Series([4.0], index=pd.to_datetime(["2026-01-01 00:01"]))
        third = pd.Series([2.0], index=pd.to_datetime(["2026-01-01 00:01:30"]))
        values = combine_aligned([base, second, third], ("-", "/"), tolerance="2min")
        self.assertEqual(len(values), 1)
        self.assertEqual(float(values.iloc[0]), 3.0)
        far = combine_aligned([base, second, third], ("-", "/"), tolerance="30s")
        self.assertTrue(far.dropna().empty)


ROOMS = [(1, "Kuhinja"), (2, "Kopalnica"), (3, "Strojnica"), (4, "Zunanji zrak")]
PARAMS = [(5, "CO2"), (6, "PM2.5")]


class FormulaTextTests(SimpleTestCase):
    def test_average_with_parentheses_round_trips(self):
        text = "(Kuhinja/CO2 + Kopalnica/CO2 + Strojnica/CO2) / 3"
        node = parse_formula_text(text, ROOMS, PARAMS)
        self.assertEqual(
            node,
            (
                "op", "/",
                (
                    "op", "+",
                    ("op", "+", (1, 5), (2, 5)),
                    (3, 5),
                ),
                ("n", 3.0),
            ),
        )
        self.assertEqual(
            formula_source(node, lambda room, param: f"{dict(ROOMS)[room]}/{dict(PARAMS)[param]}"),
            text,
        )
        encoded = encode_diff_entry(node)
        self.assertEqual(encoded, "1:5|add|2:5|add|3:5|div|n:3")
        again = parse_difference_specs([encoded], {1, 2, 3, 4}, {5, 6})
        self.assertEqual(again, [node])

    def test_precedence_and_grouped_right_side(self):
        rooms = {1: "Kuhinja", 2: "Kopalnica"}
        params = {5: "CO2"}
        names = [(room, name) for room, name in rooms.items()]
        catalog = [(param, name) for param, name in params.items()]

        def label(room, param):
            return f"{rooms[room]}/{params[param]}"

        spaced = parse_formula_text("Kuhinja / CO2 - Kopalnica / CO2 * 2", names, catalog)
        self.assertEqual(
            spaced,
            ("op", "-", (1, 5), ("op", "*", (2, 5), ("n", 2.0))),
        )
        self.assertTrue(encode_diff_entry(spaced).startswith("fx:"))
        grouped = parse_formula_text("(Kuhinja/CO2 - Kopalnica/CO2) * 2", names, catalog)
        self.assertEqual(formula_source(grouped, label), "(Kuhinja/CO2 - Kopalnica/CO2) * 2")
        self.assertEqual(encode_diff_entry(grouped), "1:5|sub|2:5|mul|n:2")
        comma = parse_formula_text("Zunanji zrak/PM2.5 - 21,5", ROOMS, PARAMS)
        self.assertEqual(comma, ("op", "-", (4, 6), ("n", 21.5)))

    def test_rejects_constants_only_and_unknown_names(self):
        with self.assertRaises(FormulaError):
            parse_formula_text("(1 + 2) / 3", ROOMS, PARAMS)
        with self.assertRaises(FormulaError):
            parse_formula_text("Kuhinja/Nope + 1", ROOMS, PARAMS)
        with self.assertRaises(FormulaError):
            parse_formula_text("(Kuhinja/CO2 + Kopalnica/CO2", ROOMS, PARAMS)

    def test_evaluate_groups_and_keeps_legacy_left_fold(self):
        index = pd.date_range("2026-01-01", periods=2, freq="h")
        kitchen = pd.Series([400.0, 490.0], index=index)
        bath = pd.Series([430.0, 470.0], index=index)
        utility = pd.Series([460.0, 450.0], index=index)

        def lookup(room, param):
            return {1: kitchen, 2: bath, 3: utility}[room]

        average = parse_formula_text(
            "(Kuhinja/CO2 + Kopalnica/CO2 + Strojnica/CO2) / 3", ROOMS, PARAMS
        )
        values = evaluate_formula(average, lookup)
        self.assertEqual(float(values.iloc[0]), (400 + 430 + 460) / 3)
        self.assertEqual(float(values.iloc[1]), (490 + 470 + 450) / 3)
        legacy = parse_difference_specs(["1:5|add|2:5|mul|n:2"], {1, 2}, {5})[0]
        folded = evaluate_formula(legacy, lookup)
        self.assertEqual(float(folded.iloc[0]), (400 + 430) * 2)
        self.assertEqual(formula_unit_of(average, lambda _room, _param: "ppm"), "ppm")

    def test_min_max_avg_round_trip_and_values(self):
        text = "avg(Kuhinja/CO2, Kopalnica/CO2, Strojnica/CO2)"
        node = parse_formula_text(text, ROOMS, PARAMS)
        self.assertEqual(
            node,
            ("fn", "avg", ((1, 5), (2, 5), (3, 5))),
        )
        self.assertEqual(
            formula_source(node, lambda room, param: f"{dict(ROOMS)[room]}/{dict(PARAMS)[param]}"),
            text,
        )
        encoded = encode_diff_entry(node)
        self.assertEqual(encoded, "fx:avg(1:5,2:5,3:5)")
        self.assertEqual(parse_difference_specs([encoded, encoded + "|0"], {1, 2, 3}, {5})[0], node)
        disabled = parse_difference_entries([encoded + "|0"], {1, 2, 3}, {5})
        self.assertFalse(disabled[0][1])

        upper = parse_formula_text("MAX(Kuhinja/CO2, 500)", ROOMS, PARAMS)
        self.assertEqual(upper, ("fn", "max", ((1, 5), ("n", 500.0))))
        self.assertEqual(encode_diff_entry(upper), "fx:max(1:5,n:500)")
        nested = parse_formula_text(
            "min(avg(Kuhinja/CO2, Kopalnica/CO2), Strojnica/CO2) + 1",
            ROOMS,
            PARAMS,
        )
        self.assertEqual(
            formula_source(nested, lambda room, param: f"{dict(ROOMS)[room]}/{dict(PARAMS)[param]}"),
            "min(avg(Kuhinja/CO2, Kopalnica/CO2), Strojnica/CO2) + 1",
        )
        self.assertEqual(
            parse_difference_specs([encode_diff_entry(nested)], {1, 2, 3}, {5}),
            [nested],
        )
        self.assertEqual(formula_unit_of(node, lambda _room, _param: "ppm"), "ppm")
        self.assertEqual(formula_unit_of(upper, lambda _room, _param: "ppm"), "ppm")
        mixed = parse_formula_text("min(Kuhinja/CO2, Kuhinja/PM2.5)", ROOMS, PARAMS)
        self.assertEqual(
            formula_unit_of(mixed, lambda _room, param: "ppm" if param == 5 else "µg/m³"),
            "Δ",
        )

        index = pd.date_range("2026-01-01", periods=3, freq="h")
        kitchen = pd.Series([400.0], index=index[:1])
        bath = pd.Series([430.0, 470.0], index=index[:2])
        utility = pd.Series([460.0, 450.0, None], index=index)

        def lookup(room, param):
            return {1: kitchen, 2: bath, 3: utility}[room]

        values = evaluate_formula(node, lookup)
        self.assertEqual(float(values.iloc[0]), (400 + 430 + 460) / 3)
        self.assertEqual(float(values.iloc[1]), (470 + 450) / 2)
        self.assertTrue(pd.isna(values.iloc[2]))
        lowest = evaluate_formula(
            parse_formula_text("min(Kuhinja/CO2, Kopalnica/CO2, 410)", ROOMS, PARAMS),
            lookup,
        )
        self.assertEqual(float(lowest.iloc[0]), 400.0)
        self.assertTrue(pd.isna(lowest.iloc[1]))
        with self.assertRaises(FormulaError):
            parse_formula_text("avg(Kuhinja/CO2)", ROOMS, PARAMS)
        with self.assertRaises(FormulaError):
            parse_formula_text("min(1, 2)", ROOMS, PARAMS)
        with self.assertRaises(FormulaError):
            parse_formula_text("avg(Kuhinja/CO2,)", ROOMS, PARAMS)

    def test_avg_ignores_a_sensor_that_stops(self):
        index = pd.date_range("2026-01-01", periods=3, freq="h")
        kitchen_gap = pd.Series([400.0, None, 420.0], index=index)
        kitchen_filled = kitchen_gap.ffill()
        bath = pd.Series([430.0, 470.0, 410.0], index=index)
        node = parse_formula_text("avg(Kuhinja/CO2, Kopalnica/CO2)", ROOMS, PARAMS)

        def lookup(room, param):
            return {1: kitchen_filled, 2: bath}[room]

        def observed(room, param):
            return {1: kitchen_gap, 2: bath}[room]

        values = evaluate_formula(node, lookup, get_observed=observed)
        self.assertEqual(float(values.iloc[0]), (400 + 430) / 2)
        self.assertEqual(float(values.iloc[1]), 470.0)
        self.assertEqual(float(values.iloc[2]), (420 + 410) / 2)

        stopped = pd.Series(
            [10.0, 11.0],
            index=pd.to_datetime(["2026-01-01 10:00", "2026-01-01 10:05"]),
        )
        still = pd.Series(
            [20.0, 21.0, 22.0],
            index=pd.to_datetime(["2026-01-01 10:00", "2026-01-01 10:05", "2026-01-01 10:10"]),
        )

        def raw(room, param):
            return {1: stopped, 2: still}[room]

        paired = evaluate_formula(node, raw, tolerance="2min")
        self.assertEqual(float(paired.loc[pd.Timestamp("2026-01-01 10:00")]), 15.0)
        self.assertEqual(float(paired.loc[pd.Timestamp("2026-01-01 10:10")]), 22.0)

    def test_range_is_highest_minus_lowest(self):
        text = "range(Kuhinja/CO2, Kopalnica/CO2, Strojnica/CO2)"
        node = parse_formula_text(text, ROOMS, PARAMS)
        self.assertEqual(node, ("fn", "range", ((1, 5), (2, 5), (3, 5))))
        self.assertEqual(
            formula_source(node, lambda room, param: f"{dict(ROOMS)[room]}/{dict(PARAMS)[param]}"),
            text,
        )
        encoded = encode_diff_entry(node)
        self.assertEqual(encoded, "fx:range(1:5,2:5,3:5)")
        self.assertEqual(parse_difference_specs([encoded], {1, 2, 3}, {5})[0], node)

        index = pd.date_range("2026-01-01", periods=2, freq="h")
        kitchen = pd.Series([400.0, None], index=index)
        bath = pd.Series([430.0, 470.0], index=index)
        utility = pd.Series([460.0, 450.0], index=index)

        def lookup(room, param):
            return {1: kitchen, 2: bath, 3: utility}[room]

        values = evaluate_formula(node, lookup)
        self.assertEqual(float(values.iloc[0]), 60.0)
        self.assertTrue(pd.isna(values.iloc[1]))
        single = evaluate_formula(
            parse_formula_text("range(Kuhinja/CO2)", ROOMS, PARAMS),
            lookup,
        )
        self.assertEqual(float(single.iloc[0]), 0.0)
        with self.assertRaises(FormulaError):
            parse_formula_text("range()", ROOMS, PARAMS)

    def test_absolute_humidity_and_vapor_pressure(self):
        rooms = ROOMS
        params = PARAMS + [(7, "Temp"), (8, "RH")]
        text = "ah(Kuhinja/Temp, Kuhinja/RH)"
        node = parse_formula_text(text, rooms, params)
        self.assertEqual(node, ("fn", "ah", ((1, 7), (1, 8))))
        self.assertEqual(
            formula_source(node, lambda room, param: f"{dict(rooms)[room]}/{dict(params)[param]}"),
            text,
        )
        self.assertEqual(formula_unit_of(node, lambda *_args: "°C"), "g/m³")
        vapor = parse_formula_text("avp(Kuhinja/Temp, 50)", rooms, params)
        self.assertEqual(formula_unit_of(vapor, lambda *_args: "%"), "Pa")
        encoded = encode_diff_entry(node)
        self.assertEqual(encoded, "fx:ah(1:7,1:8)")
        self.assertEqual(parse_difference_specs([encoded], {1}, {7, 8})[0], node)

        index = pd.date_range("2026-01-01", periods=2, freq="h")
        temp = pd.Series([20.0, None], index=index)
        rh = pd.Series([50.0, 40.0], index=index)

        def lookup(room, param):
            return {7: temp, 8: rh}[param]

        humidity = evaluate_formula(node, lookup)
        pressure = evaluate_formula(
            parse_formula_text("avp(Kuhinja/Temp, Kuhinja/RH)", rooms, params),
            lookup,
        )
        self.assertAlmostEqual(float(humidity.iloc[0]), 8.639, places=2)
        self.assertAlmostEqual(float(pressure.iloc[0]), 1168.45, places=1)
        self.assertTrue(pd.isna(humidity.iloc[1]))
        self.assertTrue(pd.isna(pressure.iloc[1]))
        fixed = evaluate_formula(
            parse_formula_text("ah(20, Kuhinja/RH)", rooms, params),
            lookup,
        )
        self.assertAlmostEqual(float(fixed.iloc[0]), 8.639, places=2)
        with self.assertRaises(FormulaError):
            parse_formula_text("ah(Kuhinja/Temp)", rooms, params)
        with self.assertRaises(FormulaError):
            parse_formula_text("avp(Kuhinja/Temp, Kuhinja/RH, 1)", rooms, params)

    def test_humidity_stack_pressure(self):
        rooms = ROOMS
        params = PARAMS + [(7, "Temp"), (8, "RH")]
        text = "hdp(Kuhinja/Temp, Kuhinja/RH, Kopalnica/Temp, Kopalnica/RH, 3)"
        node = parse_formula_text(text, rooms, params)
        self.assertEqual(node[0], "fn")
        self.assertEqual(node[1], "hdp")
        self.assertEqual(formula_unit_of(node, lambda *_args: ""), "Pa")
        encoded = encode_diff_entry(node)
        self.assertEqual(parse_difference_specs([encoded], {1, 2}, {7, 8})[0], node)

        index = pd.date_range("2026-01-01", periods=2, freq="h")
        kitchen_t = pd.Series([20.0, 20.0], index=index)
        kitchen_rh = pd.Series([60.0, None], index=index)
        bath_t = pd.Series([20.0, 20.0], index=index)
        bath_rh = pd.Series([40.0, 40.0], index=index)

        def lookup(room, param):
            return {(1, 7): kitchen_t, (1, 8): kitchen_rh, (2, 7): bath_t, (2, 8): bath_rh}[(room, param)]

        values = evaluate_formula(node, lookup)
        self.assertAlmostEqual(float(values.iloc[0]), 0.0617, places=3)
        self.assertTrue(pd.isna(values.iloc[1]))
        with self.assertRaises(FormulaError):
            parse_formula_text("hdp(Kuhinja/Temp, Kuhinja/RH)", rooms, params)

    def test_dew_point_and_mixing_ratio(self):
        rooms = ROOMS
        params = PARAMS + [(7, "Temp"), (8, "RH"), (9, "Tlak")]
        dew = parse_formula_text("dew(Kuhinja/Temp, Kuhinja/RH)", rooms, params)
        ratio = parse_formula_text("mr(Kuhinja/Temp, Kuhinja/RH, Kuhinja/Tlak)", rooms, params)
        self.assertEqual(formula_unit_of(dew, lambda *_args: ""), "°C")
        self.assertEqual(formula_unit_of(ratio, lambda *_args: ""), "g/kg")
        self.assertEqual(
            parse_difference_specs([encode_diff_entry(ratio)], {1}, {7, 8, 9})[0],
            ratio,
        )

        index = pd.date_range("2026-01-01", periods=2, freq="h")
        temp = pd.Series([20.0, 20.0], index=index)
        rh = pd.Series([50.0, None], index=index)
        pressure = pd.Series([101325.0, 101325.0], index=index)

        def lookup(room, param):
            return {7: temp, 8: rh, 9: pressure}[param]

        dew_values = evaluate_formula(dew, lookup)
        ratio_values = evaluate_formula(ratio, lookup)
        self.assertAlmostEqual(float(dew_values.iloc[0]), 9.27, places=2)
        self.assertAlmostEqual(float(ratio_values.iloc[0]), 7.256, places=2)
        self.assertTrue(pd.isna(dew_values.iloc[1]))
        self.assertTrue(pd.isna(ratio_values.iloc[1]))
        saturated = evaluate_formula(
            parse_formula_text("dew(Kuhinja/Temp, 100)", rooms, params),
            lookup,
        )
        self.assertAlmostEqual(float(saturated.iloc[0]), 20.0, places=6)
        from_hpa = evaluate_formula(
            parse_formula_text("mr(20, 50, Kuhinja/Tlak)", rooms, params),
            lambda room, param: pd.Series([1013.25, 1013.25], index=index),
        )
        self.assertAlmostEqual(float(from_hpa.iloc[0]), 7.256, places=2)
        with self.assertRaises(FormulaError):
            parse_formula_text("mr(Kuhinja/Temp, Kuhinja/RH)", rooms, params)

    def test_second_greater_is_one(self):
        rooms = ROOMS
        params = PARAMS + [(7, "CO2")]
        node = parse_formula_text("lt(Kuhinja/CO2, Kopalnica/CO2)", rooms, params)
        self.assertEqual(formula_unit_of(node, lambda *_args: "ppm"), "")
        index = pd.date_range("2026-01-01", periods=4, freq="h")
        kitchen = pd.Series([400.0, 500.0, 500.0, None], index=index)
        bath = pd.Series([450.0, 450.0, 500.0, 500.0], index=index)

        def lookup(room, param):
            return {1: kitchen, 2: bath}[room]

        values = evaluate_formula(node, lookup)
        self.assertEqual([float(v) if pd.notna(v) else None for v in values], [1.0, 0.0, 0.0, None])
        with self.assertRaises(FormulaError):
            parse_formula_text("lt(Kuhinja/CO2)", rooms, params)

    def test_variadic_function_expands_a_room_group(self):
        groups = [("Nadstropje", (1, 3, 1))]
        node = parse_formula_text("avg(Nadstropje/CO2)", ROOMS, PARAMS, groups)
        self.assertEqual(node, ("fn", "avg", ((1, 5), (3, 5))))
        mixed = parse_formula_text("min(Nadstropje/CO2, Kopalnica/CO2)", ROOMS, PARAMS, groups)
        self.assertEqual(mixed, ("fn", "min", ((1, 5), (3, 5), (2, 5))))
        span = parse_formula_text("range(Nadstropje / CO2)", ROOMS, PARAMS, groups)
        self.assertEqual(span[0], "fn")
        self.assertEqual(span[2], ((1, 5), (3, 5)))
        same_name = parse_formula_text(
            "avg(Kuhinja/CO2, Kopalnica/CO2)",
            ROOMS,
            PARAMS,
            [("Kuhinja", (2, 3))],
        )
        self.assertEqual(same_name, ("fn", "avg", ((1, 5), (2, 5))))
        with self.assertRaises(FormulaError):
            parse_formula_text("Nadstropje/CO2 + 1", ROOMS, PARAMS, groups)
        with self.assertRaises(FormulaError):
            parse_formula_text("dew(Nadstropje/CO2, 40)", ROOMS, PARAMS, groups)
        with self.assertRaises(FormulaError):
            parse_formula_text("avg(Prazno/CO2)", ROOMS, PARAMS, [("Prazno", ())])
