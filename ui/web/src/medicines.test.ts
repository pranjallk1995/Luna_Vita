import { describe, expect, it } from "vitest";

import { courseLabel, dayDoses, dayStatus, dosesByKey, dueOn, firstMonth, monthDoses, timeLabel, timesLabel, toggleSlot, trackPayload, type Dose, type Medicine, type Prescribed } from "./medicines";

const medicine = (id: number, fields: Partial<Medicine> = {}): Medicine => ({ id, name: `M${id}`, dose_times: { night: "22:00" }, active: true, ...fields });
const dose = (medicine_id: number, dose_date: string, taken: boolean, slot: Dose["slot"] = "night"): Dose => ({ medicine_id, dose_date, slot, taken });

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
      dose(1, "2026-12-06", true),
      dose(1, "2026-12-07", false),
      dose(2, "2026-12-07", true),
      dose(1, "2026-12-09", true),
    ]);
    const days = ["2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09"];
    expect(monthDoses(both, doses, days, "2026-12-08")).toEqual({ due: 5, taken: 2, missed: 1, unlogged: 2 });
  });

  it("colour a day by its doses, like the workout calendar", () => {
    const both = [medicine(1), medicine(2, { start_date: "2026-12-05" })];
    const doses = dosesByKey([
      dose(1, "2026-12-06", true),
      dose(2, "2026-12-06", true),
      dose(1, "2026-12-07", true),
      dose(1, "2026-12-08", true),
      dose(2, "2026-12-08", false),
    ]);
    expect(dayStatus(both, doses, "2026-12-06")).toBe("done");
    expect(dayStatus(both, doses, "2026-12-07")).toBe("partly");
    expect(dayStatus(both, doses, "2026-12-08")).toBe("skipped");
    expect(dayStatus(both, doses, "2026-12-09")).toBe("none");
    // Before the second one started, the first alone decides.
    expect(dayStatus(both, dosesByKey([dose(1, "2026-12-01", true)]), "2026-12-01")).toBe("done");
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
      name: "Atorvastatin 5 mg", strength: "5 mg", form: "tablet", timing: "at bed time", dose_schedule: "0-0-0-1", dose_times: { night: "22:00" },
      start_date: "2026-11-27", end_date: null, prescribed_by: "Dr. A", source_document_id: "doc", source_name: "a.pdf",
      source_key: "doc:atorvastatin5mg", prescribed_on: "2026-11-27", duration: "till review", tracked_id: null, ended: false,
    };
    const payload = trackPayload(item);
    expect(payload).not.toHaveProperty("tracked_id");
    expect(payload).not.toHaveProperty("ended");
    expect(payload.source_key).toBe("doc:atorvastatin5mg");
    expect(payload.dose_times).toEqual({ night: "22:00" });
  });

  it("taken three times a day are done once every dose is", () => {
    const examplin = medicine(1, { dose_times: { morning: "08:00", noon: "14:00", night: "22:00" } });
    const day = "2026-12-30";
    const two = [dose(1, day, true, "morning"), dose(1, day, true, "noon")];
    expect(dayDoses(examplin, dosesByKey(two), day).map(({ slot, taken }) => [slot, taken])).toEqual([["morning", true], ["noon", true], ["night", undefined]]);
    expect(dayStatus([examplin], dosesByKey(two), day)).toBe("partly");
    expect(dayStatus([examplin], dosesByKey([...two, dose(1, day, true)]), day)).toBe("done");
    expect(dayStatus([examplin], dosesByKey([...two, dose(1, day, false)]), day)).toBe("skipped");
    expect(monthDoses([examplin], dosesByKey(two), [day], day)).toEqual({ due: 3, taken: 2, missed: 0, unlogged: 1 });
  });

  it("keep their past when the time of day changes", () => {
    const moved = medicine(1, { dose_times: { morning: "08:00" } });
    const doses = dosesByKey([dose(1, "2026-12-30", true)]);
    expect(dayDoses(moved, doses, "2026-12-30")).toEqual([{ slot: "night", at: "22:00", taken: true }]);
    expect(dayDoses(moved, doses, "2026-12-31")).toEqual([{ slot: "morning", at: "08:00", taken: undefined }]);
  });

  it("say and change how often they are taken", () => {
    expect(timesLabel({ night: "22:00" })).toBe("Once a day: 10 pm");
    expect(timesLabel({ night: "22:00", morning: "08:30" })).toBe("Twice a day: 8:30 am, 10 pm");
    expect(timesLabel({ morning: "08:00", noon: "14:00", night: "22:00" })).toBe("3 times a day: 8 am, 2 pm, 10 pm");
    expect(toggleSlot({ night: "22:00" }, "noon")).toEqual({ night: "22:00", noon: "14:00" });
    expect(toggleSlot({ night: "22:00", noon: "14:00" }, "noon")).toEqual({ night: "22:00" });
    expect(toggleSlot({ night: "22:00" }, "night")).toEqual({ night: "22:00" });
  });
});
