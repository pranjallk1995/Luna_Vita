import { CalendarCheck, Check, ChevronLeft, ChevronRight, Clock, Pill, TriangleAlert, X } from "lucide-react";
import { useEffect, useState } from "react";

import { useAct, useMedicineDoses, useMedicines, vita, type Settings } from "../api";
import { dayLabel, today as todayOf } from "../clock";
import {
  SLOTS,
  courseLabel,
  dayDoses,
  dayStatus,
  dosesByKey,
  dueOn,
  firstMonth,
  monthDoses,
  slotLabel,
  timeLabel,
  timesLabel,
  toggleSlot,
  type DayDose,
  type DoseStatus,
  type DoseTimes,
  type Medicine,
  type Prescribed,
  type Slot,
} from "../medicines";
import { cellLabel, monthLabel, monthWeeks, monthsBetween } from "../workouts";
import { SectionHead } from "./shared";

const WEEKDAYS = ["M", "T", "W", "T", "F", "S", "S"];
const STATUS_TEXT: Record<DoseStatus, string> = {
  done: "all taken", skipped: "missed", partly: "partly logged", none: "not logged", off: "nothing due",
};

/** How many times a day a tracked medicine is taken, and when: parts of the day to pick, each with its time. */
function DoseTimesEditor({ item, id }: { item: Prescribed; id: number }) {
  const act = useAct();
  const [times, setTimes] = useState<DoseTimes>(item.dose_times);
  const [open, setOpen] = useState(false);
  const save = async () => {
    if (await act(() => vita.setDoseTimes(id, times), `The doses of ${item.name} could not be changed.`)) setOpen(false);
  };
  if (!open) {
    return (
      <button className="vt-med-times" type="button" aria-label={`Change the doses of ${item.name}`} onClick={() => { setTimes(item.dose_times); setOpen(true); }}>
        <Clock size={13} aria-hidden="true" />
        {timesLabel(item.dose_times)}
        <span>Change</span>
      </button>
    );
  }
  return (
    <form className="vt-med-editor" aria-label={`Doses of ${item.name}`} onSubmit={(event) => { event.preventDefault(); void save(); }}>
      {(Object.keys(SLOTS) as Slot[]).map((slot) => (
        <div key={slot}>
          <label>
            <input type="checkbox" checked={!!times[slot]} onChange={() => setTimes(toggleSlot(times, slot))} />
            {slotLabel(slot)}
          </label>
          <input className="lv-input" type="time" required aria-label={`${slotLabel(slot)} time`} disabled={!times[slot]} value={times[slot] ?? SLOTS[slot]}
            onChange={(event) => setTimes({ ...times, [slot]: event.target.value })} />
        </div>
      ))}
      <div className="vt-med-editor-actions">
        <button className="lv-button" type="button" onClick={() => setOpen(false)}>Cancel</button>
        <button className="lv-button lv-button-primary" type="submit">Save</button>
      </div>
    </form>
  );
}

/** One prescribed medicine, with a switch to track it. */
function PrescribedRow({ item }: { item: Prescribed }) {
  const act = useAct();
  const tracked = item.tracked_id !== null;
  const toggle = () =>
    act(
      () => (tracked ? vita.setMedicineActive(item.tracked_id!, false) : vita.trackMedicine(item)),
      tracked ? `${item.name} could not be removed.` : `${item.name} could not be added.`,
    );
  const details = [item.timing, courseLabel(item.start_date, item.end_date)].filter(Boolean).join(" · ");
  return (
    <li>
      <button className={tracked ? "vt-med vt-med-on" : "vt-med"} type="button" role="switch" aria-checked={tracked} aria-label={`Track ${item.name}`} onClick={toggle}>
        <span className="vt-med-switch" aria-hidden="true">
          {tracked && <Check size={14} />}
        </span>
        <span className="vt-med-text">
          <strong>
            {item.name}
            {item.ended && <span className="vt-med-chip">Course ended</span>}
          </strong>
          {details && <span>{details}</span>}
          {item.prescribed_by && <span>{item.prescribed_by}</span>}
        </span>
        <span className={tracked ? "vt-med-state vt-med-state-on" : "vt-med-state"}>{tracked ? "Tracking" : "Track"}</span>
      </button>
      {tracked && <DoseTimesEditor item={item} id={item.tracked_id!} />}
    </li>
  );
}

/** Taken or missed, for each dose due on the picked day; the active choice again clears it. */
function DayDoses({ day, due, doses, future }: { day: string; due: Medicine[]; doses: Map<string, boolean>; future: boolean }) {
  const act = useAct();
  if (!due.length) return <p className="vt-empty-note">Nothing to take on this day.</p>;
  const choose = (medicine: Medicine, dose: DayDose, taken: boolean) =>
    act(
      () => (dose.taken === taken ? vita.clearDose(medicine.id, day, dose.slot) : vita.logDose(medicine.id, day, dose.slot, taken)),
      `${medicine.name} could not be logged.`,
    );
  return (
    <ul className="vt-med-doses" aria-label={`Medicines on ${dayLabel(day)}`}>
      {due.map((medicine) => {
        const rows = dayDoses(medicine, doses, day);
        const taken = rows.filter((dose) => dose.taken).length;
        return (
          <li key={medicine.id}>
            <div>
              <strong>{medicine.name}</strong>
              <span>{[medicine.timing, rows.length > 1 && `${taken} of ${rows.length} taken`].filter(Boolean).join(" · ")}</span>
            </div>
            {rows.map((dose) => (
              <div className="vt-med-dose" key={dose.slot}>
                <span>
                  {slotLabel(dose.slot)}
                  <small>{timeLabel(dose.at)}</small>
                </span>
                <div className="vt-segments" role="group" aria-label={`${medicine.name}, ${dose.slot} of ${dayLabel(day)}`}>
                  <button className={dose.taken === true ? "vt-segment vt-segment-done" : "vt-segment"} type="button" aria-pressed={dose.taken === true}
                    disabled={future} onClick={() => choose(medicine, dose, true)}>
                    <Check size={16} />
                    Taken
                  </button>
                  <button className={dose.taken === false ? "vt-segment vt-segment-skipped" : "vt-segment"} type="button" aria-pressed={dose.taken === false}
                    disabled={future} onClick={() => choose(medicine, dose, false)}>
                    <X size={16} />
                    Missed
                  </button>
                </div>
              </div>
            ))}
          </li>
        );
      })}
    </ul>
  );
}

/** A month at a time, like the workout calendar: green when every dose was taken, red when one was missed. */
function DoseCalendar({ medicines, today, months, shown, setMonth }: { medicines: Medicine[]; today: string; months: string[]; shown: string; setMonth: (month: string) => void }) {
  const [picked, setPicked] = useState(today);
  const at = months.indexOf(shown);
  const weeks = monthWeeks(shown);
  const cells = weeks.flat().filter((cell): cell is string => !!cell);
  const { data } = useMedicineDoses(cells[0], cells[cells.length - 1]);
  const doses = dosesByKey(data ?? []);

  // At midnight the picked day moves to the new day.
  useEffect(() => setPicked(today), [today]);

  const due = medicines.filter((medicine) => dueOn(medicine, picked));

  return (
    <div className="vt-card">
      <div className="vt-cal-nav">
        <button className="lv-icon-button" type="button" aria-label="Previous month" disabled={at <= 0} onClick={() => setMonth(months[at - 1])}>
          <ChevronLeft size={16} />
        </button>
        <strong>{monthLabel(shown)}</strong>
        <button className="lv-icon-button" type="button" aria-label="Next month" disabled={at >= months.length - 1} onClick={() => setMonth(months[at + 1])}>
          <ChevronRight size={16} />
        </button>
      </div>
      <div className="vt-cal">
        {WEEKDAYS.map((name, index) => (
          <span className="vt-cal-weekday" key={index} aria-hidden="true">
            {name}
          </span>
        ))}
        {weeks.flat().map((cell, index) => {
          if (!cell) return <span className="vt-cal-day vt-cal-out" key={`${shown}-${index}`} />;
          const status = dayStatus(medicines, doses, cell);
          const classes = ["vt-cal-day", status, cell > today && "outside", cell === today && "today"].filter(Boolean).join(" ");
          return (
            <button className={classes} type="button" key={cell} aria-pressed={cell === picked} aria-label={`${cellLabel(cell)}: ${STATUS_TEXT[status]}`} onClick={() => setPicked(cell)}>
              {Number(cell.slice(8))}
            </button>
          );
        })}
      </div>
      <p className="vt-legend vt-med-legend">
        <span>
          <i className="vt-key vt-key-met" />
          all taken
        </span>
        <span>
          <i className="vt-key vt-key-partly" />
          partly logged
        </span>
        <span>
          <i className="vt-key vt-key-over" />
          missed
        </span>
      </p>
      <div className="vt-cal-detail">
        <p>
          <strong>{dayLabel(picked)}</strong> · {STATUS_TEXT[dayStatus(medicines, doses, picked)]}
        </p>
        <DayDoses day={picked} due={due} doses={doses} future={picked > today} />
      </div>
    </div>
  );
}

/** The shown month's doses up to today: how many were due, taken, missed, and not logged yet. */
function MonthSummary({ medicines, today, shown }: { medicines: Medicine[]; today: string; shown: string }) {
  const cells = monthWeeks(shown).flat().filter((cell): cell is string => !!cell);
  const { data } = useMedicineDoses(cells[0], cells[cells.length - 1]);
  const counts = monthDoses(medicines, dosesByKey(data ?? []), cells, today);
  // Of the doses logged: days not logged yet are counted apart, not as missed.
  const logged = counts.taken + counts.missed;
  const share = logged ? Math.round((counts.taken / logged) * 100) : null;
  return (
    <div className="vt-card vt-med-summary">
      <h3>
        <CalendarCheck size={16} />
        {monthLabel(shown)}
        <span>up to today</span>
      </h3>
      <div className="vt-lab-counts">
        <div className={`vt-lab-count ${share === null ? "" : share >= 90 ? "vt-lab-normal" : share >= 60 ? "vt-lab-low" : "vt-lab-abnormal"}`}>
          <strong>{share === null ? "–" : `${share}%`}</strong>
          <span>Adherence</span>
        </div>
        <div className="vt-lab-count vt-lab-normal">
          <strong>{counts.taken}</strong>
          <span>Taken</span>
        </div>
        <div className={counts.missed ? "vt-lab-count vt-lab-abnormal" : "vt-lab-count"}>
          <strong>{counts.missed}</strong>
          <span>Missed</span>
        </div>
        <div className={counts.unlogged ? "vt-lab-count vt-lab-low" : "vt-lab-count"}>
          <strong>{counts.unlogged}</strong>
          <span>Not logged</span>
        </div>
      </div>
    </div>
  );
}

/** The Health tab's medicines: pick them from your prescriptions in Luna Lexia, then log each dose of the day. */
export function Medicines({ settings }: { settings: Settings }) {
  const { data, isPending } = useMedicines();
  const today = todayOf(settings);
  const tracked = (data?.tracked ?? []).filter((medicine) => medicine.active);
  const prescribed = data?.prescribed ?? [];
  // Tracked medicines that are not on a prescription in Lexia (added by Claude, or from a removed document).
  const others = tracked.filter((medicine) => !prescribed.some((item) => item.tracked_id === medicine.id));
  const months = monthsBetween(firstMonth(tracked, today), today);
  const [month, setMonth] = useState(months[months.length - 1]);
  const shown = months.includes(month) ? month : months[months.length - 1];

  return (
    <section className="vt-meds" aria-labelledby="medicines-title">
      <SectionHead id="medicines-title" title="Medicines" />
      <div className="vt-meds-grid">
        <div className="vt-meds-side">
        <div className="vt-card">
          <h3>
            <Pill size={16} />
            From your prescriptions
          </h3>
          {data?.lexia_error && (
            <p className="lv-alert lv-alert-error vt-med-alert" role="alert">
              <TriangleAlert size={15} aria-hidden="true" />
              {data.lexia_error}
            </p>
          )}
          {isPending ? (
            <p className="vt-empty-note">Reading your prescriptions from Luna Lexia…</p>
          ) : prescribed.length || others.length ? (
            <ul className="vt-med-list" aria-label="Prescribed medicines">
              {prescribed.map((item) => (
                <PrescribedRow item={item} key={item.source_key} />
              ))}
              {others.map((medicine) => (
                <PrescribedRow key={`tracked-${medicine.id}`} item={{ ...medicine, tracked_id: medicine.id, ended: !!medicine.end_date && medicine.end_date < today }} />
              ))}
            </ul>
          ) : (
            <p className="vt-empty-note">No prescriptions yet. Upload a consultation summary to Luna Lexia, and its medicines appear here.</p>
          )}
          <p className="vt-empty-note vt-med-hint">Pick the ones to track; their doses follow the prescription until you change them. Removing one keeps its log.</p>
        </div>
        {tracked.length > 0 && <MonthSummary medicines={tracked} today={today} shown={shown} />}
        </div>
        {tracked.length ? (
          <DoseCalendar medicines={tracked} today={today} months={months} shown={shown} setMonth={setMonth} />
        ) : (
          <div className="vt-card vt-empty">
            <Pill size={28} />
            <strong>Nothing tracked yet</strong>
            <p>Pick a medicine from your prescriptions, then mark each dose taken or missed here.</p>
          </div>
        )}
      </div>
    </section>
  );
}
