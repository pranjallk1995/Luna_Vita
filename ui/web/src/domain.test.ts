import { describe, expect, it } from "vitest";

import { average, byDay, fatRange, formatMetric, measurementPayloads, measurementTable, measurementsOn, periodOf, readings, weightRange } from "./body";
import { addDays, combine, daysBetween, dayLabel, moment } from "./clock";
import { byTime, copyOf, displayTime, proteinPer100g, sortFood, sortFoods, entryErrors, foodErrors, numberError, parseClock, payloadOf, recentFoods, resolveTime, textError, type FoodDraft } from "./food";
import { NUTRIENTS, energySplit, floorStatus, limitStatus, macroPercentages, percentage, standing } from "./nutrition";
import { byPanel, change, countsOf, isOutOfRange, matching, rangeText, reportDay, resultText, seriesOf, reportsIn, snapshot, trendOf, windowed, within, type HealthReport, type LabResult } from "./health";
import { drinkAmount, drinkTime, formatMl, goalAmount, progressOf } from "./water";
import { calendarSpan, exerciseErrors, exercisePayload, monthWeeks, monthsBetween, statusOf } from "./workouts";

const IST = { time_zone: "Asia/Kolkata", utc_offset: "+05:30" };

describe("clock", () => {
  it("reads timestamps in the app's zone, and naive ones as written", () => {
    expect(moment("2026-01-01T20:00:00+00:00", IST)).toEqual({ day: "2026-01-02", hour: 1, minute: 30 });
    expect(moment("2026-01-01T07:05:00", IST)).toEqual({ day: "2026-01-01", hour: 7, minute: 5 });
    expect(moment("nonsense", IST)).toBeNull();
    expect(moment(null, IST)).toBeNull();
  });

  it("builds and walks days", () => {
    expect(combine("2026-01-01", "07:30", IST)).toBe("2026-01-01T07:30:00+05:30");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
    expect(daysBetween("2026-02-27", "2026-03-01")).toHaveLength(3);
    expect(dayLabel("2026-10-01")).toBe("1 Oct");
  });
});

describe("nutrition", () => {
  it("warns near a ceiling and flags going over", () => {
    expect(limitStatus(80, 100)).toBe("");
    expect(limitStatus(85, 100)).toBe("warning");
    expect(limitStatus(101, 100)).toBe("danger");
    expect(limitStatus(5, 0)).toBe("");
  });

  it("treats protein as a floor", () => {
    expect(floorStatus(100, 100)).toBe("success");
    expect(floorStatus(99, 100)).toBe("");
    expect(percentage(50, 200)).toBe(25);
    expect(percentage(50, 0)).toBe(0);
  });

  it("rounds macro shares to exactly 100", () => {
    expect(macroPercentages([1, 1, 1])).toEqual([34, 33, 33]);
    expect(macroPercentages([0, 0])).toEqual([0, 0]);
    expect(macroPercentages([3, 1]).reduce((sum, share) => sum + share)).toBe(100);
  });
});

describe("food time", () => {
  const timed = { consumed_at: "2026-01-01T14:05:00+05:30", time_label: null };
  const labelled = { consumed_at: "2026-01-01T00:00:00+05:30", time_label: "Morning" };

  it("prefers a recorded time and falls back to a label", () => {
    expect(displayTime(timed, IST)).toBe("2:05 PM");
    expect(displayTime(labelled, IST)).toBe("Morning");
    expect(displayTime({ consumed_at: "2026-01-01T00:00:00+05:30", time_label: "" }, IST)).toBe("12:00 AM");
  });

  it("orders timed rows and keeps label-only rows last", () => {
    const rows = [
      { id: 1, ...labelled },
      { id: 2, ...timed },
      { id: 3, consumed_at: "2026-01-01T08:00:00+05:30", time_label: null },
    ];
    expect(byTime(rows, IST).map(({ id }) => id)).toEqual([3, 2, 1]);
  });

  it("sorts a day's food by time, a nutrient, protein per 100 g or name", () => {
    const at = (clock: string) => `2026-01-01T${clock}:00+05:30`;
    const food = (id: number, clock: string, food_name: string, protein_g: number, calories: number, grams: number | null) => ({
      id, consumed_date: "2026-01-01", consumed_at: at(clock), time_label: null, food_name, quantity: "", calories, protein_g,
      carbs_g: 0, fat_g: 0, natural_sugar_g: 0, added_sugar_g: 0, grams,
    });
    const rows = [food(1, "19:00", "pringles", 9, 780, 147), food(2, "08:00", "Chicken", 75, 780, 300), food(3, "13:00", "Roti", 9, 260, null)];
    expect(sortFood(rows, "time", IST).map(({ id }) => id)).toEqual([2, 3, 1]);
    expect(sortFood(rows, "calories", IST).map(({ id }) => id)).toEqual([2, 1, 3]);
    expect(sortFood(rows, "protein_ratio", IST).map(({ id }) => id)).toEqual([2, 1, 3]);
    expect(sortFood(rows, "name", IST).map(({ id }) => id)).toEqual([2, 1, 3]);
    expect(proteinPer100g(rows[1])).toBe(25);
    expect(proteinPer100g(rows[2])).toBeNull();
  });

  it("sorts the month's foods, keeping the most often had first on ties", () => {
    const food = (name: string, count: number, days: number, protein_per_100g: number | null) => ({
      name, count, days, totals: { calories: 0, protein_g: 0 }, protein_share: 0, protein_per_100g,
      verdict: { kind: "neutral" as const, source: "rule", reason: "" },
    });
    const foods = [food("Rice", 9, 5, 2.7), food("Paneer", 4, 4, 18), food("Tea", 4, 2, null)];
    expect(sortFoods(foods, "count").map(({ name }) => name)).toEqual(["Rice", "Paneer", "Tea"]);
    expect(sortFoods(foods, "protein_ratio").map(({ name }) => name)).toEqual(["Paneer", "Rice", "Tea"]);
    expect(sortFoods(foods, "days").map(({ name }) => name)).toEqual(["Rice", "Paneer", "Tea"]);
    expect(sortFoods(foods, "name").map(({ name }) => name)).toEqual(["Paneer", "Rice", "Tea"]);
  });

  it("parses clocks", () => {
    expect(parseClock("7:30 PM")).toBe("19:30");
    expect(parseClock("12:15 am")).toBe("00:15");
    expect(parseClock("19:30")).toBe("19:30");
    expect(parseClock("7 pm")).toBe("19:00");
    expect(parseClock("Morning")).toBeNull();
    expect(parseClock("25:00")).toBeNull();
    expect(parseClock("7")).toBeNull();
  });

  it("resolves an edited cell onto the entry's own day", () => {
    expect(resolveTime("7:30 PM", timed.consumed_at, IST)).toEqual({ consumed_at: "2026-01-01T19:30:00+05:30", time_label: null });
    expect(resolveTime("After gym", timed.consumed_at, IST)).toEqual({ consumed_at: "2026-01-01T00:00:00+05:30", time_label: "After gym" });
    expect(resolveTime("", timed.consumed_at, IST).time_label).toBe("Not recorded");
    expect(resolveTime("not recorded", timed.consumed_at, IST).time_label).toBe("Not recorded");
  });
});

describe("food rules", () => {
  const draft: FoodDraft = { id: 1, remove: false, time: "9:00 AM", food_name: "Oats", quantity: "30 g", calories: "120", protein_g: "4", carbs_g: "20", fat_g: "2", natural_sugar_g: "1", added_sugar_g: "0", notes: "" };

  it("mirrors the backend's text and number rules", () => {
    expect(textError(" ", "Name", true, 10)).toBe("Name cannot be blank.");
    expect(textError("x".repeat(11), "Name", false, 10)).toMatch(/10 characters/);
    expect(textError("Oats 😀", "Name", false, 10)).toMatch(/emojis/);
    expect(textError("a\u0007b", "Name", false, 10)).toMatch(/control/);
    expect(numberError("", "Fat", 10, false)).toMatch(/valid number/);
    expect(numberError("-1", "Fat", 10, false)).toMatch(/negative/);
    expect(numberError("11", "Fat", 10, false)).toMatch(/exceed 10/);
    expect(numberError("1.5", "Calories", 10, true)).toMatch(/whole/);
  });

  it("checks only rows that stay, numbering them by position", () => {
    expect(foodErrors([draft])).toEqual([]);
    expect(foodErrors([{ ...draft, food_name: "" }, { ...draft, quantity: "" }])).toEqual([
      "Row 1 Food / supplement cannot be blank.",
      "Row 2 Quantity cannot be blank.",
    ]);
    expect(foodErrors([{ ...draft, food_name: "", remove: true }])).toEqual([]);
  });

  it("merges an edited row onto the stored entry", () => {
    const original = { id: 1, meal_type: "other", image_url: "x", consumed_date: "2026-01-01", consumed_at: "2026-01-01T09:00:00+05:30" } as never;
    const payload = payloadOf({ ...draft, notes: " " }, original, IST);
    expect(payload).toMatchObject({ meal_type: "other", image_url: "x", calories: 120, notes: null, consumed_date: "2026-01-01", time_label: null });
  });
});

describe("body", () => {
  it("names the period from the label, or else the hour", () => {
    expect(periodOf("Morning", 20)).toBe("Morning");
    expect(periodOf("evening", 7)).toBe("Night");
    expect(periodOf(null, 7)).toBe("Morning");
    expect(periodOf("", 13)).toBe("Night");
  });

  it("formats values without trailing zeros", () => {
    expect(formatMetric("weight", 72.5, "kg")).toBe("72.5 kg");
    expect(formatMetric("health_score", 80, "/100")).toBe("80/100");
    expect(formatMetric("bmi", 24.10, "index")).toBe("24.1");
  });

  it("keeps the selected day and the latest of each period", () => {
    const rows = [
      { id: 1, metric: "weight", value: 70, unit: "kg", measured_at: "2026-01-01T07:00:00+05:30", time_label: "Morning" },
      { id: 2, metric: "weight", value: 71, unit: "kg", measured_at: "2026-01-01T08:00:00+05:30", time_label: "Morning" },
      { id: 3, metric: "weight", value: 72, unit: "kg", measured_at: "2026-01-02T07:00:00+05:30", time_label: "Morning" },
      { id: 4, metric: "mystery", value: 1, unit: "x", measured_at: "2026-01-01T07:00:00+05:30", time_label: null },
    ];
    const day = measurementsOn(rows, "2026-01-01", IST);
    expect(day.map(({ id }) => id)).toEqual([1, 2]);
    expect(measurementTable(day)[0]).toEqual({ label: "Weight", Morning: "71 kg", Night: "Not recorded" });
  });

  it("builds one payload per entered metric", () => {
    const payloads = measurementPayloads({ weight: "70.5", bmi: "", bmr: "1600" }, "2026-01-01T07:00:00+05:30", "Morning", " ");
    expect(payloads.map(({ metric }) => metric)).toEqual(["weight", "bmr"]);
    expect(payloads[0]).toMatchObject({ value: 70.5, unit: "kg", time_label: "Morning", notes: null });
  });

  it("draws bars from sensible floors", () => {
    const series = readings(
      [
        { measured_at: "2026-01-01T07:00:00+05:30", value: 72.4, time_label: "Morning" },
        { measured_at: "2026-01-01T21:00:00+05:30", value: 73.1, time_label: "Night", estimated: true },
      ],
      IST,
    );
    expect(weightRange(series)).toEqual([71, 74]);
    expect(average(series)).toBeCloseTo(72.75);
    expect(average([])).toBeNull();
    expect(byDay(series).get("2026-01-01")?.Night?.estimated).toBe(true);
    const fat = series.map((reading) => ({ ...reading, value: 20 }));
    expect(fatRange(fat, 12)[0]).toBe(9);
    expect(fatRange(fat, 18)[0]).toBe(15);
  });
});

describe("workouts", () => {
  it("reads status", () => {
    expect(statusOf()).toBe("none");
    expect(statusOf({ done: true } as never)).toBe("done");
    expect(statusOf({ done: false } as never)).toBe("skipped");
  });

  it("covers whole months including the selected day", () => {
    expect(calendarSpan("2026-02-10", "2026-02-20", "2026-03-05")).toEqual(["2026-02-01", "2026-03-31"]);
    expect(calendarSpan("2026-02-10", "2026-02-20", "2026-01-05")).toEqual(["2026-01-01", "2026-02-28"]);
    expect(monthsBetween("2026-11-15", "2027-01-02")).toEqual(["2026-11-01", "2026-12-01", "2027-01-01"]);
  });

  it("lays a month out Monday first", () => {
    const weeks = monthWeeks("2026-02-01");
    expect(weeks[0].slice(0, 6)).toEqual([null, null, null, null, null, null]);
    expect(weeks[0][6]).toBe("2026-02-01");
    expect(weeks.flat().filter(Boolean)).toHaveLength(28);
    expect(weeks.every((week) => week.length === 7)).toBe(true);
  });

  it("turns blanks into nulls and requires a name", () => {
    expect(exercisePayload({ exercise: " Squat ", type: "", sets: "3", reps: "", weight_kg: "62.5", duration_min: "", notes: " " }, "2026-01-01")).toEqual({
      day: "2026-01-01", exercise: "Squat", type: null, notes: null, sets: 3, reps: null, weight_kg: 62.5, duration_min: null,
    });
    expect(exerciseErrors([{ id: 1, remove: false, exercise: " ", type: "", sets: "", reps: "", weight_kg: "", duration_min: "", notes: "" }])).toEqual(["Row 1: exercise name is required."]);
  });
});

describe("daily redesign", () => {
  const nutrient = (key: string) => NUTRIENTS.find((item) => item.key === key)!;

  it("splits energy by protein, carbs and fat, without counting sugar twice", () => {
    // 41.8 g protein and 173.5 g carbs at 4 kcal/g, 33.3 g fat at 9 kcal/g.
    const split = energySplit({ protein_g: 41.8, carbs_g: 173.5, fat_g: 33.3, natural_sugar_g: 20, added_sugar_g: 11 });
    expect(split.map((part) => part.share)).toEqual([14, 60, 26]);
    expect(split.map((part) => part.label)).toEqual(["Protein", "Carbs", "Fat"]);
    expect(energySplit({}).map((part) => part.share)).toEqual([0, 0, 0]);
  });

  it("words a goal as to go and a limit as left, over or under", () => {
    expect(standing(nutrient("protein"), 41.8, 145)).toEqual({ status: "", text: "103.2 g to go" });
    expect(standing(nutrient("protein"), 150, 145)).toEqual({ status: "success", text: "Goal reached" });
    expect(standing(nutrient("carbs"), 173.5, 295)).toEqual({ status: "", text: "121.5 g left" });
    expect(standing(nutrient("fat"), 93.3, 80)).toEqual({ status: "danger", text: "13.3 g over" });
    expect(standing(nutrient("sugars"), 45, 50).status).toBe("warning");
    expect(standing(nutrient("calories"), 1168, 2400).text).toBe("1,232 kcal left");
  });

  it("words monthly averages", () => {
    expect(standing(nutrient("protein"), 127.9, 145, true).text).toBe("17.1 g short");
    expect(standing(nutrient("protein"), 150, 145, true).text).toBe("Goal met on average");
    expect(standing(nutrient("sugars"), 37, 50, true).text).toBe("13.0 g under");
  });
});

describe("food actions", () => {
  const entry = (id: number, name: string, at: string) =>
    ({
      id,
      food_name: name,
      quantity: "1 bowl",
      consumed_at: at,
      consumed_date: at.slice(0, 10),
      calories: 300,
      protein_g: 10,
      carbs_g: 40,
      fat_g: 8,
      natural_sugar_g: 2,
      added_sugar_g: 1,
      image_url: "https://visia.example/api/public/images/x",
      time_label: null,
      notes: null,
    }) as Parameters<typeof copyOf>[0];

  it("offers each recent food once, newest first", () => {
    const rows = [entry(1, "Apple", "2026-11-01T09:00:00+05:30"), entry(2, "Noodles", "2026-11-02T12:00:00+05:30"), entry(3, "apple ", "2026-11-02T18:00:00+05:30")];
    expect(recentFoods(rows, 8).map((row) => row.id)).toEqual([3, 2]);
    expect(recentFoods(rows, 1).map((row) => row.id)).toEqual([3]);
  });

  it("copies an entry, at a new time when given, keeping its photo", () => {
    const original = entry(7, "Noodles", "2026-11-02T02:00:00+05:30");
    expect(copyOf(original)).toMatchObject({ food_name: "Noodles", consumed_at: original.consumed_at, image_url: original.image_url, meal_type: "other" });
    const later = copyOf(original, { consumed_at: "2026-11-02T19:40:00+05:30", consumed_date: "2026-11-02", time_label: null });
    expect(later.consumed_at).toBe("2026-11-02T19:40:00+05:30");
    expect(later).not.toHaveProperty("id");
  });

  it("checks one edited food without row numbers", () => {
    const draft = { ...draftRow(), food_name: "", calories: "-1" };
    expect(entryErrors(draft)).toEqual(["Food / supplement cannot be blank.", "Calories cannot be negative."]);
  });
});

function draftRow(): FoodDraft {
  return { id: 1, remove: false, time: "7:30 PM", food_name: "Apple", quantity: "1", calories: "95", protein_g: "0.5", carbs_g: "25", fat_g: "0.3", natural_sugar_g: "19", added_sugar_g: "0", notes: "" };
}

describe("water", () => {
  const zone = { time_zone: "Asia/Kolkata", utc_offset: "+05:30" };

  it("shows amounts in ml, and in litres from a litre up when asked", () => {
    expect(formatMl(250)).toBe("250 ml");
    expect(formatMl(1250)).toBe("1,250 ml");
    expect(formatMl(1250, true)).toBe("1.25 L");
    expect(formatMl(3000, true)).toBe("3 L");
    expect(formatMl(750, true)).toBe("750 ml");
  });

  it("fills the bar up to the goal and says when it is reached", () => {
    expect(progressOf(750, 3000)).toEqual({ width: 25, reached: false });
    expect(progressOf(3500, 3000)).toEqual({ width: 100, reached: true });
    expect(progressOf(100, 0)).toEqual({ width: 0, reached: false });
  });

  it("accepts whole millilitres within limits", () => {
    expect(drinkAmount("330")).toBe(330);
    expect(drinkAmount("")).toMatch(/whole millilitres/);
    expect(drinkAmount("2.5")).toMatch(/whole millilitres/);
    expect(drinkAmount("-1")).toMatch(/whole millilitres/);
    expect(drinkAmount("6000")).toMatch(/at most/);
    expect(goalAmount("2500")).toBe(2500);
    expect(goalAmount("100")).toMatch(/between/);
  });

  it("gives a drink's time in the app's zone, or nothing for an untimed one", () => {
    expect(drinkTime("2026-11-16T03:35:00+00:00", zone)).toBe("9:05 AM");
    expect(drinkTime("2026-11-16T21:10:00+05:30", zone)).toBe("9:10 PM");
    expect(drinkTime(null, zone)).toBe("");
  });
});

describe("health reports", () => {
  const result = (fields: Partial<LabResult>): LabResult => ({ test_name: "Test", status: "normal", history: [], ...fields });

  it("prints results and ranges as the report does", () => {
    expect(resultText({ value: 4.0, unit: "mmol/L" })).toBe("4 mmol/L");
    expect(resultText({ value: null, value_text: "Negative", unit: "mg/dL" })).toBe("Negative");
    expect(rangeText({ reference_range: "<= 199.9" })).toBe("<= 199.9");
    expect(rangeText({ reference_low: 13, reference_high: 17 })).toBe("13 – 17");
    expect(rangeText({ reference_high: 99.9 })).toBe("≤ 99.9");
    expect(rangeText({})).toBe("—");
  });

  it("groups by panel, out-of-range panels first, and filters by words", () => {
    const results = [
      result({ test_name: "Hemoglobin", panel: "Complete Blood Count" }),
      result({ test_name: "Cholesterol - LDL", panel: "Lipid Profile", status: "high" }),
      result({ test_name: "Colour", value_text: "Yellow" }),
    ];
    expect(byPanel(results).map(([panel]) => panel)).toEqual(["Complete Blood Count", "Lipid Profile", "Other tests"]);
    expect(byPanel(results, true)[0][0]).toBe("Lipid Profile");
    expect(matching(results, "ldl", false).map((found) => found.test_name)).toEqual(["Cholesterol - LDL"]);
    expect(matching(results, "lipid cholesterol", false)).toHaveLength(1);
    expect(matching(results, "", true).map((found) => found.status)).toEqual(["high"]);
    expect(isOutOfRange("abnormal") && !isOutOfRange("unknown")).toBe(true);
  });

  it("shows how a result moved since its last earlier value", () => {
    const ldl = result({ value: 142, history: [{ date: "2025-09-12", value: 161 }] });
    expect(change(ldl)).toMatchObject({ delta: -19, direction: "down" });
    expect(change(result({ value: 5 }))).toBeNull();
    expect(seriesOf(ldl, "2026-03-09").map((point) => point.value)).toEqual([161, 142]);
    expect(reportDay("2026-03-09")).toBe("9 Mar 2026");
    expect(reportDay(null)).toBe("Undated");
  });
});

describe("health report snapshots", () => {
  const lab = (test_name: string, value: number, history: { date: string; value: number }[] = []): LabResult =>
    ({ test_name, value, unit: "mg/dL", status: "normal", history });
  const report = (document_id: string, date: string, results: LabResult[]): HealthReport =>
    ({ document_id, name: document_id, date, collection_date: date, pending_tests: [], review_flags: [], results, counts: countsOf(results) });
  const october = report("oct", "2025-09-12", [lab("Cholesterol - LDL", 161), lab("Cholesterol- VLDL", 19)]);
  const april = report("apr", "2026-03-09", [lab("Cholesterol - LDL", 142, [{ date: "2025-09-12", value: 161 }]), lab("HbA1c", 5.1)]);
  const reports = [april, october];

  it("shows every test detected up to the chosen report, older ones marked", () => {
    const rows = snapshot(reports, april);
    expect(rows.map((row) => row.test_name)).toEqual(["Cholesterol - LDL", "HbA1c", "Cholesterol- VLDL"]);
    expect(rows[2].from_report).toEqual({ document_id: "oct", date: "2025-09-12" });
    expect(rows[0].from_report).toBeUndefined();
  });

  it("leaves out reports after the chosen one", () => {
    expect(snapshot(reports, october).map((row) => row.test_name)).toEqual(["Cholesterol - LDL", "Cholesterol- VLDL"]);
  });

  it("ends a trend at the chosen report, within the window", () => {
    const [ldl, , vldl] = snapshot(reports, april);
    expect(trendOf(ldl, april, "5").map((point) => point.value)).toEqual([161, 142]);
    expect(trendOf(vldl, april, "5")).toEqual([{ date: "2025-09-12", value: 19, unit: "mg/dL", status: "normal" }]);
    const points = Array.from({ length: 8 }, (_, index) => ({ date: `2020-0${index + 1}-01`, value: index }));
    expect(windowed(points, "5").map((point) => point.value)).toEqual([3, 4, 5, 6, 7]);
    expect(windowed(points, "all")).toHaveLength(8);
  });

  it("keeps only reports and values collected in a date range", () => {
    const range = { from: "2026-01-01", to: "2026-12-31" };
    expect(reportsIn(reports, "range", range)).toEqual([april]);
    expect(reportsIn(reports, "5", range)).toEqual(reports);
    expect(within(null, {})).toBe(false);
    const [ldl] = snapshot(reportsIn(reports, "range", range), april);
    expect(trendOf(ldl, april, "range", range).map((point) => point.value)).toEqual([142]);
    expect(trendOf(ldl, april, "range", { to: "2026-03-09" }).map((point) => point.value)).toEqual([161, 142]);
    // A range leaves out the older report's tests too.
    expect(snapshot(reportsIn(reports, "range", range), april).map((row) => row.test_name)).toEqual(["Cholesterol - LDL", "HbA1c"]);
  });
});
