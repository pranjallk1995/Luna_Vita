import { describe, expect, it } from "vitest";

import { courseLabel, dayStatus, dosesByKey, dueOn, firstMonth, monthDoses, timeLabel, trackPayload, type Medicine, type Prescribed } from "./medicines";

const medicine = (id: number, fields: Partial<Medicine> = {}): Medicine => ({ id, name: `M${id}`, remind_at: "22:00", active: true, ...fields });

describe("medicines", () => {
  it("are due only within their course, and only while tracked", () => {
    const course = medicine(1, { start_date: "2025-11-24", end_date: "2025-12-03" });
    expect(dueOn(course, "2025-11-24")).toBe(true);
    expect(dueOn(course, "2025-12-03")).toBe(true);
    expect(dueOn(course, "2025-12-04")).toBe(false);
    expect(dueOn(medicine(2, { start_date: "2026-11-27" }), "2030-01-01")).toBe(true);
    expect(dueOn(medicine(3, { active: false }), "2026-12-08")).toBe(false);
  });

  it("count the month's doses up to today, leaving out the days to come", () => {
    const both = [medicine(1), medicine(2, { start_date: "2026-12-07" })];
    const doses = dosesByKey([
      { medicine_id: 1, dose_date: "2026-12-06", taken: true },
      { medicine_id: 1, dose_date: "2026-12-07", taken: false },
      { medicine_id: 2, dose_date: "2026-12-07", taken: true },
      { medicine_id: 1, dose_date: "2026-12-09", taken: true },
    ]);
    const days = ["2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"];
    expect(monthDoses(both, doses, days, "2026-12-08")).toEqual({ due: 5, taken: 2, missed: 1, unlogged: 2 });
  });

  it("colour a day by its doses, like the workout calendar", () => {
    const both = [medicine(1), medicine(2, { start_date: "2026-12-05" })];
    const doses = dosesByKey([
      { medicine_id: 1, dose_date: "2026-12-06", taken: true },
      { medicine_id: 2, dose_date: "2026-12-06", taken: true },
      { medicine_id: 1, dose_date: "2026-12-07", taken: true },
      { medicine_id: 1, dose_date: "2026-12-08", taken: true },
      { medicine_id: 2, dose_date: "2026-12-08", taken: false },
    ]);
    expect(dayStatus(both, doses, "2026-12-06")).toBe("done");
    expect(dayStatus(both, doses, "2026-12-07")).toBe("partly");
    expect(dayStatus(both, doses, "2026-12-08")).toBe("skipped");
    expect(dayStatus(both, doses, "2026-12-09")).toBe("none");
    // Before the second one started, the first alone decides.
    expect(dayStatus(both, dosesByKey([{ medicine_id: 1, dose_date: "2026-12-01", taken: true }]), "2026-12-01")).toBe("done");
    expect(dayStatus([], doses, "2026-12-08")).toBe("off");
  });

  it("read times and courses as people say them", () => {
    expect(timeLabel("22:00")).toBe("10 pm");
    expect(timeLabel("21:30")).toBe("9:30 pm");
    expect(timeLabel("00:05")).toBe("12:05 am");
    expect(timeLabel("12:00")).toBe("12 pm");
    expect(courseLabel("2026-11-27", null)).toBe("27 Nov 2026 – till review");
    expect(courseLabel("2025-11-24", "2025-12-03")).toBe("24 Nov – 3 Dec 2025");
    expect(courseLabel("2025-12-24", "2026-01-03")).toBe("24 Dec 2025 – 3 Jan 2026");
    expect(courseLabel(null, null)).toBe("");
  });

  it("open the calendar from the earliest course, never after this month", () => {
    expect(firstMonth([medicine(1, { start_date: "2026-11-27" }), medicine(2, { start_date: "2025-11-24", active: false })], "2026-12-08")).toBe("2026-11-01");
    expect(firstMonth([medicine(1, { start_date: "2027-01-05" })], "2026-12-08")).toBe("2026-12-01");
    expect(firstMonth([], "2026-12-08")).toBe("2026-12-01");
  });

  it("track a prescribed one with the fields the backend keeps", () => {
    const item: Prescribed = {
      name: "Atorvastatin 5 mg", strength: "5 mg", form: "tablet", timing: "at bed time", dose_schedule: "0-0-0-1",
      start_date: "2026-11-27", end_date: null, prescribed_by: "Dr. A", source_document_id: "doc", source_name: "a.pdf",
      source_key: "doc:atorvastatin5mg", prescribed_on: "2026-11-27", duration: "till review", tracked_id: null, ended: false,
    };
    const payload = trackPayload(item);
    expect(payload).not.toHaveProperty("tracked_id");
    expect(payload).not.toHaveProperty("ended");
    expect(payload.source_key).toBe("doc:atorvastatin5mg");
  });
});
