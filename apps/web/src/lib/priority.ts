import { etaState, formatDateTime } from "./format";
import type { OrderStatus } from "./types";

// Sisa waktu (jam kerja) sampai janji di bawah angka ini membuat pesanan ditandai "Segera".
export const PRIORITY_SLACK_HOURS = 4;

// Hasil penjadwalan antrean (Least Slack Time) untuk pesanan yang belum dikerjakan. Slack negatif
// (waktu sudah tidak cukup) juga "Segera"; yang sudah lewat janji tampil sebagai "Terlambat".
export function isUrgent(
  o: {
    status: OrderStatus;
    slack_hours?: number | null;
    promised_ready_at: string | null;
    ready_at?: string | null;
  },
  now: number,
): boolean {
  if (o.status !== "RECEIVED" || o.slack_hours === null || o.slack_hours === undefined) return false;
  if (etaState({ promised_ready_at: o.promised_ready_at, ready_at: o.ready_at ?? null }, now) === "late") return false;
  return o.slack_hours <= PRIORITY_SLACK_HOURS;
}

export function workDuration(hours: number): string {
  return `±${hours.toLocaleString("id-ID", { maximumFractionDigits: 1 })} jam`;
}

// Pesanan yang sedang diproses: target selesai = mulai dikerjakan + lama kerja. Lewat dari target
// biasanya berarti cucian sudah selesai tapi belum ditandai Siap, padahal sistem sudah menganggap
// mesinnya kosong untuk pesanan berikutnya dan pelanggan belum dapat kabar siap.
export function doneLabel(
  o: { status: OrderStatus; target_done_at?: string | null },
  now: number,
): { text: string; overdue: boolean } | null {
  if (o.status !== "PROCESSING" || !o.target_done_at || now <= 0) return null;
  const target = new Date(o.target_done_at).getTime();
  if (now <= target) return { text: `Target selesai ${formatDateTime(o.target_done_at)}`, overdue: false };
  return {
    text: `Lewat target selesai (${formatDateTime(o.target_done_at)}). Kalau sudah selesai, tandai siap.`,
    overdue: true,
  };
}

const hoursText = (h: number) => h.toLocaleString("id-ID", { maximumFractionDigits: 1 });

type StartInfo = {
  slack_hours: number | null;
  latest_start_at: string | null;
  wait_hours?: number | null;
  wait_for?: string | null;
};

// Jam kerja telat bila mulai secepatnya: urutan memakai slack LST murni, sedangkan waktu tunggu
// mesin/petugas yang sedang dipakai hanya dipakai di sini sebagai peringatan.
function lateBy(o: StartInfo): number {
  return (o.wait_hours ?? 0) - (o.slack_hours ?? 0);
}

export function atRisk(o: StartInfo): boolean {
  return o.slack_hours !== null && lateBy(o) > 0;
}

// Slack LST ditampilkan sebagai batas mulai supaya mudah dibaca: janji dikurangi lama kerja.
// Bila mesin/petugas masih dipakai pesanan yang sedang diproses, waktu tunggunya ikut disebut.
// Pesanan yang sudah lewat janji tidak memakainya karena label "Terlambat" sudah cukup.
export function startLabel(o: StartInfo): string | null {
  if (o.slack_hours === null || !o.latest_start_at) return null;
  const wait =
    o.wait_hours && o.wait_for ? `${o.wait_for} baru kosong ±${hoursText(o.wait_hours)} jam lagi` : null;
  const late = atRisk(o) ? `bisa telat ±${hoursText(lateBy(o))} jam` : null;
  if (o.slack_hours < 0) {
    return wait ? `${wait[0].toUpperCase()}${wait.slice(1)} · ${late}` : `Harus mulai sekarang · ${late}`;
  }
  const start = `Mulai paling lambat ${formatDateTime(o.latest_start_at)}`;
  if (!wait) return start;
  return late ? `${start} · ${wait}, ${late}` : `${start} · ${wait}`;
}

