/* Shared half-hour timetable blocks for student and teacher schedule views. */
function scheduleTimeMinutes(value) {
  const match = String(value || "").match(/^(\d{1,2}):(\d{2})(?::\d{2})?$/);
  if (!match) return null;
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  return hour < 24 && minute < 60 ? hour * 60 + minute : null;
}

function minutesToTimeLabel(minutes) {
  if (minutes == null) return "-";
  const hour = Math.floor(minutes / 60);
  const minute = minutes % 60;
  return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour >= 12 && hour < 24 ? "PM" : "AM"}`;
}

function scheduleOverlaps(entry, slot) {
  return entry.startMinutes < slot.end && entry.endMinutes > slot.start;
}

function scheduleTimeSlots(operatingStart, operatingEnd, entries) {
  let start = scheduleTimeMinutes(operatingStart) ?? 15 * 60;
  let end = scheduleTimeMinutes(operatingEnd) ?? 20 * 60;
  if (start >= end) {
    start = 15 * 60;
    end = 20 * 60;
  }
  for (const entry of entries) {
    start = Math.min(start, entry.startMinutes);
    end = Math.max(end, entry.endMinutes);
  }

  const slots = [];
  for (let minute = Math.floor(start / 30) * 30; minute < end; minute += 30) {
    slots.push({
      start: minute,
      end: minute + 30,
      label: `${minutesToTimeLabel(minute)} – ${minutesToTimeLabel(minute + 30)}`,
    });
  }
  return slots;
}
