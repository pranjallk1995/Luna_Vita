/** Medicines picked from prescriptions in Luna Lexia, and the taken / missed calendar. */

export type Medicine = {
  id: number;
  name: string;
  strength?: string | null;
  form?: string | null;
  timing?: string | null;
  dose_schedule?: string | null;
  remind_at: string;
  start_date?: string | null;
  end_date?: string | null;
  prescribed_by?: string | null;
  source_key?: string | null;
  active: boolean;
};

export type Prescribed = Omit<Medicine, "id" | "active" | "remind_at"> & {
  prescribed_on?: string | null;
  duration?: string | null;
  source_document_id?: string | null;
  source_name?: string | null;
  tracked_id: number | null;
  ended: boolean;
};

export type MedicineOverview = { today: string; tracked: Medicine[]; prescribed: Prescribed[]; lexia_error: string | null };

export type Dose = { medicine_id: number; dose_date: string; taken: boolean };

/** done: every dose due that day taken; skipped: one missed; partly: some taken, the rest not logged. */
export type DoseStatus = "done" | "skipped" | "partly" | "none" | "off";

/** Whether a tracked medicine is to be taken on a day: between its first and last days, either open. */
export const dueOn = (medicine: Pick<Medicine, "active" | "start_date" | "end_date">, day: string) =>
  medicine.active && (!medicine.start_date || medicine.start_date <= day) && (!medicine.end_date || day <= medicine.end_date);

/** Each dose logged, by "medicine id/day". */
export const doseKey = (medicineId: number, day: string) => `${medicineId}/${day}`;

export function dosesByKey(doses: Dose[]): Map<string, boolean> {
  return new Map(doses.map((dose) => [doseKey(dose.medicine_id, dose.dose_date), dose.taken]));
}

/** How a day went: off when nothing was due. */
export function dayStatus(medicines: Medicine[], doses: Map<string, boolean>, day: string): DoseStatus {
  const due = medicines.filter((medicine) => dueOn(medicine, day));
  if (!due.length) return "off";
  const logged = due.map((medicine) => doses.get(doseKey(medicine.id, day)));
  if (logged.includes(false)) return "skipped";
  if (logged.every((taken) => taken === true)) return "done";
  return logged.includes(true) ? "partly" : "none";
}

/** Doses due on the given days up to today, and how many were taken, missed, or not logged. */
export function monthDoses(medicines: Medicine[], doses: Map<string, boolean>, days: string[], today: string) {
  const counts = { due: 0, taken: 0, missed: 0, unlogged: 0 };
  for (const day of days.filter((cell) => cell <= today)) {
    for (const medicine of medicines.filter((item) => dueOn(item, day))) {
      const taken = doses.get(doseKey(medicine.id, day));
      counts.due += 1;
      if (taken === true) counts.taken += 1;
      else if (taken === false) counts.missed += 1;
      else counts.unlogged += 1;
    }
  }
  return counts;
}

/** "22:00" as "10 pm", "21:30" as "9:30 pm". */
export function timeLabel(clock: string): string {
  const [hours, minutes] = clock.split(":").map(Number);
  const hour = hours % 12 || 12;
  return `${hour}${minutes ? `:${String(minutes).padStart(2, "0")}` : ""} ${hours < 12 ? "am" : "pm"}`;
}

/** "27 Nov 2026 – till review", "24 Nov – 3 Dec 2025". */
export function courseLabel(start?: string | null, end?: string | null): string {
  const label = (day: string, year: boolean) =>
    new Date(`${day}T00:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", ...(year ? { year: "numeric" } : {}), timeZone: "UTC" });
  if (!start && !end) return "";
  if (!end) return `${label(start!, true)} – till review`;
  if (!start) return `until ${label(end, true)}`;
  return `${label(start, start.slice(0, 4) !== end.slice(0, 4))} – ${label(end, true)}`;
}

/** The first day of the month the calendar opens from: the earliest tracked course, never after this month. */
export function firstMonth(medicines: Medicine[], today: string): string {
  const starts = medicines.filter((medicine) => medicine.active && medicine.start_date).map((medicine) => medicine.start_date!);
  const earliest = [today, ...starts].sort()[0];
  return `${earliest.slice(0, 7)}-01`;
}

/** What tracking a prescribed medicine sends: the fields the backend keeps. */
export function trackPayload(item: Prescribed) {
  const { name, strength, form, timing, dose_schedule, start_date, end_date, prescribed_by, source_document_id, source_name, source_key } = item;
  return { name, strength, form, timing, dose_schedule, start_date, end_date, prescribed_by, source_document_id, source_name, source_key };
}
