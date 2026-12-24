import { useEffect, useState } from "react";

const moscowDate = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Moscow", year: "numeric", month: "2-digit", day: "2-digit",
});

function moscowDay(now: Date) {
  const parts = moscowDate.formatToParts(now);
  return ["year", "month", "day"].map((part) => parts.find(({ type }) => type === part)?.value).join("-");
}

function shiftDate(value: string, days: number) {
  const day = new Date(`${value}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() + days);
  return day.toISOString().slice(0, 10);
}

export function completedDays(today: string) {
  return { start: shiftDate(today, -14), end: shiftDate(today, -1) };
}

export function previousMonth(today: string) {
  const end = shiftDate(`${today.slice(0, 7)}-01`, -1);
  return { start: `${end.slice(0, 7)}-01`, end };
}

export function useMoscowDay() {
  const [today, setToday] = useState(() => moscowDay(new Date()));
  useEffect(() => {
    let timer: number;
    function refresh() {
      window.clearTimeout(timer);
      const now = new Date();
      const day = moscowDay(now);
      setToday(day);
      const next = Date.parse(`${shiftDate(day, 1)}T00:00:00+03:00`);
      timer = window.setTimeout(refresh, next - now.getTime());
    }
    refresh();
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      window.clearTimeout(timer);
    };
  }, []);
  return today;
}
