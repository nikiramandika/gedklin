"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "@/lib/api";
import { STATUS_ACTION, etaState, formatDateTime, formatRupiah, relativeEta, summarizeItems } from "@/lib/format";
import { atRisk, doneLabel, isUrgent, startLabel } from "@/lib/priority";
import type { Order } from "@/lib/types";
import { useNow } from "@/lib/useNow";

import {
  IconAlert,
  IconClock,
  IconList,
  IconPackageCheck,
  IconPhone,
  IconRefresh,
  IconSearch,
} from "../icons";
import {
  Button,
  EmptyState,
  ErrorText,
  ExpressBadge,
  IconButton,
  Loading,
  PaymentBadge,
  StatusBadge,
  UrgentBadge,
  inputClass,
  tileClass,
  tileListClass,
} from "../ui";
import { OrderActionDialog, type OrderDialog } from "./OrderActions";
import { OrderDetailDrawer } from "./OrderDetailDrawer";

// Papan dibagi per tahap kerja: setiap tab hanya punya satu jenis aksi, jadi kasir bisa menyelesaikan satu tahap sekaligus.
export type BoardTab = "received" | "processing" | "ready";

const REFRESH_MS = 30_000;
const DAY_MS = 86_400_000;

export const BOARD_TABS: { key: BoardTab; label: string; short: string }[] = [
  { key: "received", label: "Belum diproses", short: "Masuk" },
  { key: "processing", label: "Diproses", short: "Proses" },
  { key: "ready", label: "Siap diambil", short: "Siap" },
];

type BoardFilter = "all" | "late" | "waiting" | "express" | "unpaid";

// Filter cepat per tab: kasir biasanya mencari yang mendesak, bukan membaca seluruh antrean.
const BOARD_FILTERS: Record<BoardTab, { key: BoardFilter; label: string }[]> = {
  received: [
    { key: "all", label: "Semua" },
    { key: "late", label: "Terlambat" },
    { key: "express", label: "Express" },
    { key: "unpaid", label: "Belum lunas" },
  ],
  processing: [
    { key: "all", label: "Semua" },
    { key: "late", label: "Terlambat" },
    { key: "express", label: "Express" },
    { key: "unpaid", label: "Belum lunas" },
  ],
  ready: [
    { key: "all", label: "Semua" },
    { key: "waiting", label: "Menunggu ≥ 3 hari" },
    { key: "unpaid", label: "Belum lunas" },
    { key: "express", label: "Express" },
  ],
};

function matchesFilter(o: Order, filter: BoardFilter, now: number): boolean {
  switch (filter) {
    case "late":
      return etaState(o, now) === "late";
    case "waiting":
      return !!o.ready_at && now > 0 && now - new Date(o.ready_at).getTime() >= 3 * DAY_MS;
    case "express":
      return o.is_express;
    case "unpaid":
      return !o.is_paid;
    default:
      return true;
  }
}

export function useBoardData(refreshKey: number) {
  const [queue, setQueue] = useState<Order[] | null>(null);
  const [ready, setReady] = useState<Order[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(
    () =>
      Promise.all([
        api<Order[]>("/orders/queue"),
        api<Order[]>("/orders?status=READY&limit=200"),
      ])
        .then(([q, r]) => {
          setQueue(q);
          setReady(r);
          setError(null);
        })
        .catch((err: Error) => setError(err.message)),
    [],
  );

  useEffect(() => {
    reload();
    const id = setInterval(reload, REFRESH_MS);
    return () => clearInterval(id);
  }, [reload, refreshKey]);

  // Urutan antrean dari server dipertahankan: yang sedang diproses dulu, lalu yang paling mendesak
  // (sisa waktu sampai janji dikurangi lama pengerjaan dari berat; Least Slack Time).
  const received = queue?.filter((o) => o.status === "RECEIVED") ?? null;
  const processing = queue?.filter((o) => o.status === "PROCESSING") ?? null;

  return { queue, received, processing, ready, error, reload };
}

export function boardCount(board: ReturnType<typeof useBoardData>, tab: BoardTab): number | undefined {
  const list = tab === "received" ? board.received : tab === "processing" ? board.processing : board.ready;
  return list?.length;
}

export function OrderBoard({
  tab,
  onTabChange,
  board,
  highlightId,
  onStatusChanged,
}: {
  tab: BoardTab;
  onTabChange: (tab: BoardTab) => void;
  board: ReturnType<typeof useBoardData>;
  highlightId: number | null;
  onStatusChanged: (message: string) => void;
}) {
  const { error, reload } = board;
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Order[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [detailId, setDetailId] = useState<number | null>(null);
  const [detailVersion, setDetailVersion] = useState(0);
  const [dialog, setDialog] = useState<OrderDialog>(null);
  const [shownQuery, setShownQuery] = useState("");
  const lastQuery = useRef("");
  // Filter terikat ke tab tempat ia dipilih, jadi otomatis kembali ke "Semua" saat tab berganti.
  const [filterState, setFilterState] = useState<{ tab: BoardTab; key: BoardFilter }>({ tab, key: "all" });
  const filter = filterState.tab === tab ? filterState.key : "all";
  const scrollRef = useRef<HTMLDivElement>(null);
  const now = useNow();

  const runSearch = useCallback(async (q: string) => {
    lastQuery.current = q;
    setShownQuery(q.trim());
    if (!q.trim()) {
      setResults(null);
      return;
    }
    setSearching(true);
    try {
      setResults(await api<Order[]>(`/orders?q=${encodeURIComponent(q.trim())}`));
      setActionError(null);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Gagal mencari");
    } finally {
      setSearching(false);
    }
  }, []);

  function clearSearch() {
    setQuery("");
    lastQuery.current = "";
    setShownQuery("");
    setResults(null);
  }

  async function refresh() {
    setRefreshing(true);
    await reload();
    if (lastQuery.current) await runSearch(lastQuery.current);
    setRefreshing(false);
  }

  async function afterChange(message: string) {
    onStatusChanged(message);
    setDetailVersion((v) => v + 1);
    await reload();
    if (lastQuery.current) await runSearch(lastQuery.current);
  }

  async function advance(order: Order) {
    const next = order.next_status;
    if (!next) return;
    if (next === "READY" || next === "PICKED_UP") {
      setDialog({ kind: next === "READY" ? "ready" : "pickup", order });
      return;
    }
    setActionError(null);
    try {
      await api(`/orders/${order.id}/status`, { method: "POST", body: { to_status: next } });
      await afterChange(`${order.tracking_code} · ${STATUS_DONE[next]}`);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Gagal mengubah status");
    }
  }

  const searchMode = results !== null || searching;
  const tabList = tab === "received" ? board.received : tab === "processing" ? board.processing : board.ready;
  const list = searchMode ? results : tabList && tabList.filter((o) => matchesFilter(o, filter, now));
  const showFilters = !searchMode && !!tabList?.length;

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: 0 });
  }, [tab, filter, searchMode]);

  return (
    <section className="@container flex min-h-0 flex-col rounded-2xl bg-surface shadow-card lg:h-[calc(100dvh-3rem)] lg:min-h-[32rem]">
      <h2 className="px-4 pt-4 text-base font-semibold text-ink lg:hidden">
        {searchMode ? "Hasil pencarian" : BOARD_TABS.find((t) => t.key === tab)?.label}
      </h2>
      <header className="hidden px-3 pt-3 sm:px-4 lg:block">
        <div role="tablist" aria-label="Tahap pesanan" className="flex gap-1 overflow-x-auto rounded-xl bg-canvas p-1">
          {BOARD_TABS.map((t) => {
            const active = !searchMode && tab === t.key;
            const count = boardCount(board, t.key);
            return (
              <button
                key={t.key}
                role="tab"
                aria-selected={active}
                onClick={() => {
                  clearSearch();
                  onTabChange(t.key);
                }}
                className={`inline-flex h-9 shrink-0 items-center gap-2 rounded-lg px-3 text-sm font-medium transition-colors duration-150 pointer-coarse:h-11 ${
                  active ? "bg-surface text-brand-700 shadow-tile" : "text-muted hover:bg-surface/70 hover:text-ink"
                }`}
              >
                {t.label}
                {count !== undefined && (
                  <span
                    className={`tabular rounded-full px-1.5 text-xs font-medium leading-5 ${
                      active ? "bg-brand-600 text-white" : "bg-surface text-muted"
                    }`}
                  >
                    {count}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </header>

      <form
        className="flex items-center gap-2 px-3 py-3 sm:px-4"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          runSearch(query);
        }}
      >
        <div className="relative flex-1">
          <IconSearch size={16} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-faint" />
          <input
            className={`${inputClass} pl-9`}
            type="search"
            enterKeyHint="search"
            placeholder="Kode, nama, atau WA"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              if (!e.target.value) clearSearch();
            }}
            aria-label="Cari pesanan"
          />
        </div>
        <Button type="submit" variant="secondary" loading={searching} disabled={!query.trim()}>
          Cari
        </Button>
        <IconButton
          label="Muat ulang"
          icon={IconRefresh}
          size={16}
          onClick={refresh}
          className={refreshing ? "[&_svg]:animate-spin" : ""}
        />
      </form>

      {searchMode && (
        <div className="mx-3 mb-2 flex items-center justify-between gap-3 rounded-lg bg-subtle px-3 py-2 text-sm sm:mx-4">
          <span className="text-muted">
            Hasil untuk <span className="font-medium text-ink">“{shownQuery}”</span>
            {results && <span className="tabular"> · {results.length}</span>}
          </span>
          <button type="button" onClick={clearSearch} className="font-medium text-brand-600 hover:text-brand-700">
            Tutup pencarian
          </button>
        </div>
      )}

      {showFilters && (
        <div role="group" aria-label="Saring pesanan" className="flex shrink-0 gap-2 overflow-x-auto px-3 pb-3 sm:px-4">
          {BOARD_FILTERS[tab].map((f) => {
            const active = filter === f.key;
            const count = f.key === "all" ? tabList.length : tabList.filter((o) => matchesFilter(o, f.key, now)).length;
            return (
              <button
                key={f.key}
                type="button"
                aria-pressed={active}
                disabled={!active && count === 0}
                onClick={() => setFilterState({ tab, key: f.key })}
                className={`inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full px-3 text-sm font-medium ring-1 ring-inset transition-colors duration-150 disabled:cursor-not-allowed disabled:text-faint disabled:ring-line pointer-coarse:h-10 ${
                  active
                    ? "bg-brand-600 text-white ring-brand-600"
                    : "text-ink-2 ring-line-strong hover:bg-brand-50 hover:text-brand-700 hover:ring-brand-300"
                }`}
              >
                {f.label}
                <span className={`tabular text-xs ${active ? "text-white/80" : "text-muted"}`}>{count}</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Desktop: hanya bagian ini yang di-scroll; tab, pencarian, dan filter tetap di tempat. */}
      <div ref={scrollRef} className="min-h-0 flex-1 lg:overflow-y-auto lg:border-t lg:border-line lg:pt-2">
        {(error || actionError) && (
          <div className="space-y-2 p-3 sm:p-4">
            <ErrorText message={error} />
            <ErrorText message={actionError} />
          </div>
        )}

        {list === null ? (
          <Loading rows={5} />
        ) : list.length === 0 ? (
          searchMode ? (
            <EmptyState icon={IconSearch} title="Tidak ditemukan">
              Cek ejaan nama, nomor WA, atau kode.
            </EmptyState>
          ) : filter !== "all" ? (
            <EmptyState icon={IconList} title="Tidak ada yang cocok">
              <button
                type="button"
                onClick={() => setFilterState({ tab, key: "all" })}
                className="font-medium text-brand-600 hover:text-brand-700"
              >
                Tampilkan semua
              </button>
            </EmptyState>
          ) : (
            <EmptyBoard tab={tab} />
          )
        ) : (
          <ul className={tileListClass}>
            {list.map((o) => (
              <OrderRow
                key={o.id}
                order={o}
                showPosition={!searchMode && tab !== "ready"}
                showStatus={searchMode}
                highlight={o.id === highlightId}
                onAdvance={advance}
                onOpen={() => setDetailId(o.id)}
              />
            ))}
          </ul>
        )}
      </div>

      <OrderDetailDrawer
        orderId={detailId}
        version={detailVersion}
        onClose={() => setDetailId(null)}
        onAdvance={advance}
        onPay={(order) => setDialog({ kind: "payment", order })}
        onChanged={afterChange}
      />
      <OrderActionDialog
        dialog={dialog}
        onClose={() => setDialog(null)}
        onDone={(_, message) => {
          setDialog(null);
          afterChange(message);
        }}
      />
    </section>
  );
}

const STATUS_DONE: Record<string, string> = {
  PROCESSING: "mulai diproses",
  READY: "ditandai siap diambil",
  PICKED_UP: "sudah diambil",
};

function EmptyBoard({ tab }: { tab: BoardTab }) {
  if (tab === "received")
    return (
      <EmptyState icon={IconList} title="Tidak ada cucian baru">
        Nota yang baru disimpan muncul di sini.
      </EmptyState>
    );
  if (tab === "processing")
    return (
      <EmptyState icon={IconClock} title="Tidak ada yang sedang diproses">
        Tekan “Mulai Proses” saat cucian masuk mesin.
      </EmptyState>
    );
  return (
    <EmptyState icon={IconPackageCheck} title="Rak kosong">
      Belum ada cucian yang menunggu diambil.
    </EmptyState>
  );
}

function OrderRow({
  order: o,
  showPosition,
  showStatus,
  highlight,
  onAdvance,
  onOpen,
}: {
  order: Order;
  showPosition: boolean;
  showStatus: boolean;
  highlight: boolean;
  onAdvance: (o: Order) => Promise<void>;
  onOpen: () => void;
}) {
  const now = useNow();
  const [busy, setBusy] = useState(false);
  // Stempel status "menjejak" hanya saat status berubah, bukan setiap kali daftar dimuat.
  const [shownStatus, setShownStatus] = useState(o.status);
  const [stampKey, setStampKey] = useState(0);
  if (shownStatus !== o.status) {
    setShownStatus(o.status);
    setStampKey((k) => k + 1);
  }

  // Terlambat diukur dari janji standar di nota.
  const timing = etaState(o, now);
  const overdue = timing === "late";
  const urgent = showPosition && isUrgent(o, now);
  const start = showPosition && o.status === "RECEIVED" && !overdue ? startLabel(o) : null;
  const done = showPosition ? doneLabel(o, now) : null;
  const waitingDays = o.ready_at && now > 0 ? Math.floor((now - new Date(o.ready_at).getTime()) / DAY_MS) : 0;

  async function run() {
    setBusy(true);
    await onAdvance(o);
    setBusy(false);
  }

  // Di tab Siap diambil, kata "Siap" berulang; cukup tanggalnya. Di hasil cari, labelnya tetap perlu.
  const eta = o.ready_at
    ? {
        main: showStatus ? `Siap ${formatDateTime(o.ready_at)}` : formatDateTime(o.ready_at),
        sub: waitingDays > 0 ? `menunggu ${waitingDays} hari` : "siap hari ini",
      }
    : overdue
      ? { main: "Terlambat", sub: `janji ${formatDateTime(o.promised_ready_at)}` }
      : {
          main: formatDateTime(o.promised_ready_at),
          sub: now > 0 ? relativeEta(o.promised_ready_at, now) : null,
        };
  const etaTone = overdue ? "text-danger-700" : waitingDays >= 3 ? "text-warn-700" : "text-ink";
  const restCol = showPosition ? "col-start-2" : "col-start-1";

  return (
    <li
      // Seluruh kartu membuka detail; tombol aksi dan link nota di dalamnya tetap bekerja sendiri.
      onClick={(e) => {
        if ((e.target as HTMLElement).closest("a, button:not([data-open-detail])")) return;
        onOpen();
      }}
      className={`${tileClass} grid cursor-pointer items-start gap-x-3 gap-y-2 px-4 py-3 active:scale-[0.995] ${
        showPosition
          ? "grid-cols-[1.25rem_minmax(0,1fr)] @xl:grid-cols-[1.25rem_minmax(0,1fr)_9.5rem_8rem]"
          : showStatus
            ? "grid-cols-[minmax(0,1fr)] @xl:grid-cols-[minmax(0,1fr)_9.5rem_6.5rem_8rem]"
            : "grid-cols-[minmax(0,1fr)] @xl:grid-cols-[minmax(0,1fr)_9.5rem_8rem]"
      } @xl:items-center ${
        overdue ? "bg-danger-50/50 hover:bg-danger-50" : highlight ? "bg-brand-50 animate-[fade-in_600ms_ease-out]" : ""
      }`}
    >
      {showPosition && (
        <span
          className={`tabular pt-0.5 text-right text-sm font-medium @xl:pt-0 text-faint`}
          aria-label={`Urutan ${o.queue_position}`}
        >
          {o.queue_position}
        </span>
      )}

      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <button
            type="button"
            onClick={onOpen}
            className="truncate rounded text-left text-base font-medium text-ink underline-offset-4 hover:text-brand-700 hover:underline"
            title="Lihat detail pesanan"
          >
            {o.customer.name}
          </button>
          {(urgent || (showPosition && overdue)) && <UrgentBadge late={overdue} />}
          {o.is_express && <ExpressBadge />}
          {o.ready_at && <PaymentBadge paid={o.is_paid} />}
          {!o.customer.has_whatsapp && (
            <span className="inline-flex items-center gap-1 rounded bg-subtle px-1.5 py-0.5 text-xs text-muted ring-1 ring-inset ring-line">
              <IconPhone size={11} />
              Tanpa WA
            </span>
          )}
          {o.rack_location && (
            <span className="inline-flex items-center gap-1 rounded bg-subtle px-1.5 py-0.5 text-xs text-muted ring-1 ring-inset ring-line">
              Rak <span className="font-mono font-semibold text-ink">{o.rack_location}</span>
            </span>
          )}
          {showStatus && (
            <span className="@xl:hidden">
              <StatusBadge status={o.status} />
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={onOpen}
          tabIndex={-1}
          className="mt-0.5 line-clamp-2 text-left text-sm text-ink-2"
        >
          {summarizeItems(o.items)}
        </button>
        <p className="mt-0.5 flex items-center gap-x-1.5 text-xs text-muted">
          <Link href={`/nota/${o.id}`} target="_blank" className="serial hover:underline" title="Buka nota">
            {o.tracking_code}
          </Link>
          <span aria-hidden="true">·</span>
          <span className="tabular">{formatRupiah(o.price_total)}</span>
          {start && (
            <>
              <span aria-hidden="true">·</span>
              <span
                title="Janji siap dikurangi lama kerja. Antrean diurutkan dari sisa waktu terkecil (Least Slack Time), termasuk waktu menunggu mesin atau petugas yang sedang dipakai."
                className={`tabular ${atRisk(o) ? "font-medium text-danger-700" : urgent ? "font-medium text-warn-700" : ""}`}
              >
                {start}
              </span>
            </>
          )}
          {done && (
            <>
              <span aria-hidden="true">·</span>
              <span
                title="Mulai dikerjakan ditambah lama kerja. Setelah lewat, mesin dianggap kosong untuk antrean berikutnya."
                className={`tabular ${done.overdue ? "font-medium text-warn-700" : ""}`}
              >
                {done.overdue ? "Lewat target selesai, cek & tandai siap" : done.text}
              </span>
            </>
          )}
        </p>
      </div>

      <div className={`${restCol} flex items-center gap-1.5 text-sm @xl:col-start-auto @xl:block @xl:text-right ${etaTone}`}>
        {overdue && <IconAlert size={14} className="shrink-0 @xl:hidden" />}
        {!overdue && <IconClock size={14} className="shrink-0 text-faint @xl:hidden" />}
        <span className="tabular font-medium @xl:block">{eta.main}</span>
        {eta.sub && (
          <span className="tabular text-muted @xl:block @xl:text-xs">
            <span aria-hidden="true" className="@xl:hidden">
              ·{" "}
            </span>
            {eta.sub}
          </span>
        )}
      </div>

      {showStatus && (
        <span key={stampKey} className={`hidden @xl:inline-flex ${stampKey ? "animate-stamp" : ""}`}>
          <StatusBadge status={o.status} />
        </span>
      )}

      <div className={`${restCol} @xl:col-start-auto`}>
        {o.next_status && (
          <Button
            variant={o.next_status === "READY" ? "primary" : "secondary"}
            size="sm"
            className="w-full"
            loading={busy}
            onClick={run}
          >
            {STATUS_ACTION[o.next_status]}
          </Button>
        )}
      </div>
    </li>
  );
}
