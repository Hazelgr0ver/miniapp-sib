import { useEffect, useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../utils/api";
import {
    Table,
    TableHeader,
    TableRow,
    TableHead,
    TableCell,
} from "../components/ui/Table";

const WEEK_LABELS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];
const MONTH_LABELS = ["1", "5", "10", "15", "20", "25", "30"];
const EMPTY_WEEK_BUCKETS = [0, 0, 0, 0, 0, 0, 0];
const DAY_MS = 24 * 60 * 60 * 1000;

const formatMoney = (value) => {
    const amount = Number(value || 0);
    return amount.toLocaleString("ru-RU", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    });
};

const parseRecordDate = (value) => {
    if (!value) return null;
    if (value instanceof Date) {
        return Number.isNaN(value.getTime()) ? null : value;
    }

    const raw = String(value).trim();
    if (!raw) return null;

    let parsed = new Date(raw);
    if (!Number.isNaN(parsed.getTime())) {
        return parsed;
    }

    // Backend may serialize datetime as "YYYY-MM-DD HH:MM:SS+00:00".
    if (raw.includes(" ")) {
        parsed = new Date(raw.replace(" ", "T"));
        if (!Number.isNaN(parsed.getTime())) {
            return parsed;
        }
    }

    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) {
        parsed = new Date(`${raw}T00:00:00`);
        if (!Number.isNaN(parsed.getTime())) {
            return parsed;
        }
    }

    return null;
};

const formatDate = (value) => {
    const date = parseRecordDate(value);
    if (!date) return "--";
    return date.toLocaleDateString("ru-RU", {
        day: "2-digit",
        month: "2-digit",
    });
};

const monthName = (year, month) => {
    const text = new Date(year, month - 1, 1).toLocaleDateString("ru-RU", {
        month: "long",
        year: "numeric",
    });
    return text.charAt(0).toUpperCase() + text.slice(1);
};

const formatDayMonthLocal = (date) => {
    const day = String(date.getDate()).padStart(2, "0");
    const month = String(date.getMonth() + 1).padStart(2, "0");
    return `${day}.${month}`;
};

const formatDateLongLocal = (date) => {
    const day = String(date.getDate()).padStart(2, "0");
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const year = date.getFullYear();
    return `${day}.${month}.${year}`;
};

const parseDateParam = (value) => {
    if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
        return null;
    }

    const [rawYear, rawMonth, rawDay] = value.split("-");
    const year = Number(rawYear);
    const month = Number(rawMonth);
    const day = Number(rawDay);

    if (!Number.isInteger(year) || !Number.isInteger(month) || !Number.isInteger(day)) {
        return null;
    }

    if (month < 1 || month > 12 || day < 1 || day > 31) {
        return null;
    }

    const date = new Date(year, month - 1, day);
    if (
        date.getFullYear() !== year ||
        date.getMonth() !== month - 1 ||
        date.getDate() !== day
    ) {
        return null;
    }

    return date;
};

const parseFilterFromSearch = (search) => {
    const params = new URLSearchParams(search);
    const filter = params.get("filter");

    if (filter === "month") {
        const year = Number(params.get("year"));
        const month = Number(params.get("month"));
        if (
            Number.isInteger(year) &&
            Number.isInteger(month) &&
            month >= 1 &&
            month <= 12
        ) {
            return { type: "month", year, month };
        }
    }

    if (filter === "range") {
        const from = parseDateParam(params.get("from"));
        const to = parseDateParam(params.get("to"));

        if (from && to) {
            if (from.getTime() <= to.getTime()) {
                return { type: "range", from, to };
            }
            return { type: "range", from: to, to: from };
        }

        if (from) {
            return { type: "range", from, to: from };
        }

        if (to) {
            return { type: "range", from: to, to: to };
        }
    }

    return { type: "week" };
};

const getCurrentWeekRangeUtc = () => {
    const now = new Date();
    const start = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));
    const day = start.getUTCDay();
    const shiftToMonday = day === 0 ? -6 : 1 - day;

    start.setUTCDate(start.getUTCDate() + shiftToMonday);

    const end = new Date(start);
    end.setUTCDate(end.getUTCDate() + 7);

    return { start, end };
};

const getMonthRangeUtc = (year, month) => {
    const start = new Date(Date.UTC(year, month - 1, 1));
    const end = new Date(Date.UTC(year, month, 1));
    return { start, end };
};

const isInRange = (date, start, end) => {
    const ts = date.getTime();
    return ts >= start.getTime() && ts < end.getTime();
};

const sortRowsByClosedAtDesc = (rows) => {
    rows.sort((a, b) => {
        const leftTs = parseRecordDate(a?.closed_at)?.getTime() ?? 0;
        const rightTs = parseRecordDate(b?.closed_at)?.getTime() ?? 0;
        return rightTs - leftTs;
    });
};

const buildRangeStats = (rows, filter) => {
    const start = new Date(filter.from.getFullYear(), filter.from.getMonth(), filter.from.getDate());
    const endInclusive = new Date(filter.to.getFullYear(), filter.to.getMonth(), filter.to.getDate());
    const endExclusive = new Date(endInclusive);
    endExclusive.setDate(endExclusive.getDate() + 1);

    const filteredRows = [];

    for (const row of rows) {
        const closedAt = parseRecordDate(row?.closed_at);
        if (!closedAt || !isInRange(closedAt, start, endExclusive)) {
            continue;
        }
        filteredRows.push(row);
    }

    sortRowsByClosedAtDesc(filteredRows);

    const totalDays = Math.max(1, Math.ceil((endExclusive.getTime() - start.getTime()) / DAY_MS));
    const periodLabel = `Период: ${formatDateLongLocal(start)} - ${formatDateLongLocal(endInclusive)}`;

    if (totalDays <= 31) {
        const labels = Array.from({ length: totalDays }, (_, index) => {
            const bucketDate = new Date(start.getTime() + index * DAY_MS);
            return formatDayMonthLocal(bucketDate);
        });
        const buckets = Array.from({ length: totalDays }, () => 0);

        for (const row of filteredRows) {
            const closedAt = parseRecordDate(row?.closed_at);
            if (!closedAt) continue;
            const dayStartTs = new Date(
                closedAt.getFullYear(),
                closedAt.getMonth(),
                closedAt.getDate()
            ).getTime();
            const bucket = Math.floor((dayStartTs - start.getTime()) / DAY_MS);
            if (bucket < 0 || bucket >= totalDays) {
                continue;
            }
            const pnl = Number(row?.realized_pnl || 0);
            buckets[bucket] = Number((buckets[bucket] + pnl).toFixed(2));
        }

        return {
            labels,
            buckets,
            rows: filteredRows,
            periodLabel,
        };
    }

    const weekCount = Math.max(1, Math.ceil(totalDays / 7));
    const labels = Array.from({ length: weekCount }, (_, index) => {
        const weekStart = new Date(start.getTime() + index * 7 * DAY_MS);
        const weekEndExclusive = new Date(
            Math.min(endExclusive.getTime(), weekStart.getTime() + 7 * DAY_MS)
        );
        const weekEnd = new Date(weekEndExclusive.getTime() - DAY_MS);
        return `${formatDayMonthLocal(weekStart)}-${formatDayMonthLocal(weekEnd)}`;
    });
    const buckets = Array.from({ length: weekCount }, () => 0);

    for (const row of filteredRows) {
        const closedAt = parseRecordDate(row?.closed_at);
        if (!closedAt) continue;
        const dayStartTs = new Date(
            closedAt.getFullYear(),
            closedAt.getMonth(),
            closedAt.getDate()
        ).getTime();
        const bucket = Math.floor((dayStartTs - start.getTime()) / (7 * DAY_MS));
        if (bucket < 0 || bucket >= weekCount) {
            continue;
        }
        const pnl = Number(row?.realized_pnl || 0);
        buckets[bucket] = Number((buckets[bucket] + pnl).toFixed(2));
    }

    return {
        labels,
        buckets,
        rows: filteredRows,
        periodLabel,
    };
};

const buildStatsByFilter = (rows, filter) => {
    if (filter.type === "month") {
        const { start, end } = getMonthRangeUtc(filter.year, filter.month);
        const buckets = [...EMPTY_WEEK_BUCKETS];
        const filteredRows = [];

        for (const row of rows) {
            const closedAt = parseRecordDate(row?.closed_at);
            if (!closedAt || !isInRange(closedAt, start, end)) {
                continue;
            }

            filteredRows.push(row);
            const day = closedAt.getUTCDate();
            const bucket = Math.min(Math.floor((day - 1) / 5), 6);
            const pnl = Number(row?.realized_pnl || 0);
            buckets[bucket] = Number((buckets[bucket] + pnl).toFixed(2));
        }

        sortRowsByClosedAtDesc(filteredRows);

        return {
            labels: MONTH_LABELS,
            buckets,
            rows: filteredRows,
            periodLabel: `Период: ${monthName(filter.year, filter.month)}`,
        };
    }

    if (filter.type === "range") {
        return buildRangeStats(rows, filter);
    }

    const { start, end } = getCurrentWeekRangeUtc();
    const buckets = [...EMPTY_WEEK_BUCKETS];
    const filteredRows = [];

    for (const row of rows) {
        const closedAt = parseRecordDate(row?.closed_at);
        if (!closedAt || !isInRange(closedAt, start, end)) {
            continue;
        }

        filteredRows.push(row);
        const day = closedAt.getUTCDay();
        const bucket = day === 0 ? 6 : day - 1;
        const pnl = Number(row?.realized_pnl || 0);
        buckets[bucket] = Number((buckets[bucket] + pnl).toFixed(2));
    }

    sortRowsByClosedAtDesc(filteredRows);

    return {
        labels: WEEK_LABELS,
        buckets,
        rows: filteredRows,
        periodLabel: "Период: Неделя",
    };
};

const Statistics = () => {
    const location = useLocation();
    const activeFilter = useMemo(
        () => parseFilterFromSearch(location.search),
        [location.search]
    );

    const [pnlSummary, setPnlSummary] = useState({ realized_pnl: 0, total_fees: 0, roi_percent: 0 });
    const [periodLabel, setPeriodLabel] = useState("Период: Неделя");
    const [chartLabels, setChartLabels] = useState(WEEK_LABELS);
    const [chartBuckets, setChartBuckets] = useState(EMPTY_WEEK_BUCKETS);
    const [deals, setDeals] = useState([]);
    const [allDeals, setAllDeals] = useState([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");

    useEffect(() => {
        let active = true;

        const loadStats = async () => {
            setLoading(true);
            setError("");

            try {
                const [pnl, positions] = await Promise.all([
                    api.get("/api/stats/pnl"),
                    api.get("/api/stats/positions"),
                ]);

                if (!active) return;

                setPnlSummary({
                    realized_pnl: Number(pnl?.realized_pnl || 0),
                    total_fees: Number(pnl?.total_fees || 0),
                    roi_percent: Number(pnl?.roi_percent || 0),
                });

                const allRows = Array.isArray(positions?.rows) ? positions.rows : [];
                const sortedAllRows = [...allRows];
                sortRowsByClosedAtDesc(sortedAllRows);
                const filteredStats = buildStatsByFilter(allRows, activeFilter);

                setChartLabels(filteredStats.labels);
                setChartBuckets(filteredStats.buckets);
                setDeals(filteredStats.rows);
                setAllDeals(sortedAllRows);
                setPeriodLabel(filteredStats.periodLabel);
            } catch (err) {
                if (!active) return;
                setError(err?.message || "Не удалось загрузить статистику");
                setChartLabels(WEEK_LABELS);
                setChartBuckets(EMPTY_WEEK_BUCKETS);
                setDeals([]);
                setAllDeals([]);
                setPeriodLabel("Период: Неделя");
            } finally {
                if (active) setLoading(false);
            }
        };

        loadStats();

        return () => {
            active = false;
        };
    }, [activeFilter]);

    const maxAbsValue = useMemo(
        () => Math.max(1, ...chartBuckets.map((value) => Math.abs(Number(value) || 0))),
        [chartBuckets]
    );
    const hasChartData = chartBuckets.some((value) => Number(value) !== 0);
    const isDenseChart = chartLabels.length > 14;
    const barSlotWidth =
        chartLabels.length > 42 ? 22 : chartLabels.length > 28 ? 26 : chartLabels.length > 18 ? 30 : 36;
    const chartMinWidth = isDenseChart ? Math.max(680, chartLabels.length * barSlotWidth) : 0;
    const labelStep =
        chartLabels.length <= 12 ? 1 : chartLabels.length <= 24 ? 2 : chartLabels.length <= 40 ? 3 : 4;
    const dealsForTable = deals.length > 0 ? deals : allDeals;
    const showAllDealsFallback = !loading && deals.length === 0 && allDeals.length > 0;

    return (
        <div className="w-full bg-zinc-900">
            <div className="relative w-full">
                <div className="mb-4 md:mb-6 relative">
                    <h2 className="text-xs md:text-2xl font-bold font-pragmatica text-white mb-1 md:mb-0">
                        Доходы/расходы
                    </h2>
                    <div className="text-base md:text-3xl font-bold font-despair text-zinc-500">
                        {formatMoney(pnlSummary.realized_pnl)} USDT
                    </div>

                    <div className="absolute top-0 right-0 flex items-center gap-1.5 md:gap-2">
                        <Link
                            to="/statistics?filter=week"
                            className="h-6 md:h-10 px-3 md:px-5 rounded-[69px] md:rounded-[122.88px] flex items-center justify-center transition-colors bg-zinc-700/70 hover:bg-zinc-600/70"
                        >
                            <span className="text-[11px] md:text-lg font-normal font-pragmatica text-white">
                                Сброс
                            </span>
                        </Link>

                        <Link
                            to="/calendar"
                            className="w-20 h-6 md:w-36 md:h-10 rounded-[69px] md:rounded-[122.88px] flex items-center justify-center transition-colors bg-white/40 hover:bg-white/50"
                        >
                            <span className="text-xs md:text-xl font-normal font-pragmatica text-white">
                                фильтр
                            </span>
                        </Link>
                    </div>
                </div>

                <div className="mb-3 md:mb-4">
                    <span className="text-[10px] md:text-sm font-pragmatica text-zinc-500">
                        {periodLabel}
                    </span>
                </div>

                {!!error && (
                    <div className="mb-3 text-red-400 text-xs md:text-sm font-pragmatica">
                        Ошибка загрузки статистики: {error}
                    </div>
                )}

                <div className="relative w-full md:max-w-[980px] h-72 md:h-[30rem] bg-neutral-600/20 rounded-2xl md:rounded-3xl p-3 md:p-5">
                    <div className="relative h-full w-full overflow-x-auto overflow-y-hidden">
                        <div
                            className="relative h-full"
                            style={isDenseChart ? { minWidth: `${chartMinWidth}px` } : undefined}
                        >
                            <div className="absolute inset-x-2 md:inset-x-3 top-3 md:top-4 bottom-10 md:bottom-12 flex flex-col justify-between pointer-events-none">
                                {[0, 1, 2, 3].map((i) => (
                                    <div key={i} className="w-full h-px bg-neutral-500/30" />
                                ))}
                            </div>

                            <div
                                className={`relative h-full flex items-end ${
                                    isDenseChart
                                        ? "gap-1 md:gap-1.5 pb-8 md:pb-10 px-2"
                                        : "justify-between gap-1 md:gap-2 pb-8 md:pb-10 px-1"
                                }`}
                            >
                                {chartLabels.map((label, index) => {
                                    const value = Number(chartBuckets[index] || 0);
                                    const height = value === 0
                                        ? 4
                                        : Math.max(8, Math.round((Math.abs(value) / maxAbsValue) * 100));
                                    const barClass = value > 0
                                        ? "bg-lime-200/40"
                                        : value < 0
                                            ? "bg-red-500/40"
                                            : "bg-zinc-700/50";
                                    const showLabel =
                                        chartLabels.length <= 12 ||
                                        index % labelStep === 0 ||
                                        index === chartLabels.length - 1;

                                    return (
                                        <div
                                            key={`${label}-${index}`}
                                            className={`${isDenseChart ? "" : "flex-1"} flex flex-col items-center justify-end h-full relative`}
                                            style={isDenseChart
                                                ? {
                                                    width: `${barSlotWidth}px`,
                                                    minWidth: `${barSlotWidth}px`,
                                                    flex: `0 0 ${barSlotWidth}px`,
                                                }
                                                : undefined}
                                        >
                                            <div
                                                className={`${isDenseChart ? "w-2.5 md:w-3.5" : "w-3.5 md:w-8"} rounded-2xl md:rounded-3xl ${barClass}`}
                                                style={{ height: `${height}%` }}
                                            />
                                            <div
                                                className="absolute bottom-[-22px] md:bottom-[-26px] w-full px-0.5 text-zinc-500 text-[9px] md:text-xs font-normal font-pragmatica text-center whitespace-nowrap overflow-hidden text-ellipsis"
                                                title={label}
                                            >
                                                {showLabel ? label : ""}
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>

                            <div className="absolute bottom-[24px] md:bottom-[28px] left-[10px] md:left-[14px] right-[10px] md:right-[14px] h-0 outline outline-1 md:outline-2 outline-offset-[-0.50px] outline-neutral-500" />
                        </div>
                    </div>

                    {!hasChartData && !loading && (
                        <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
                            <span className="text-zinc-600 text-xs md:text-base font-pragmatica">
                                Нет данных за выбранный период
                            </span>
                        </div>
                    )}

                    {loading && (
                        <div className="absolute inset-0 flex items-center justify-center pointer-events-none">
                            <span className="text-zinc-500 text-xs md:text-base font-pragmatica">
                                Загружаем данные...
                            </span>
                        </div>
                    )}
                </div>

                <div className="flex gap-4 mt-4 md:mt-6">
                    <div className="flex items-center gap-1.5">
                        <div className="w-3 h-3 md:w-4 md:h-4 bg-lime-200/40 rounded-sm" />
                        <span className="text-xs md:text-sm font-pragmatica text-zinc-400">
                            Доход
                        </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                        <div className="w-3 h-3 md:w-4 md:h-4 bg-red-500/40 rounded-sm" />
                        <span className="text-xs md:text-sm font-pragmatica text-zinc-400">
                            Расход
                        </span>
                    </div>
                </div>
            </div>

            <div className="mt-8">
                <h2 className="text-xs md:text-2xl font-bold font-pragmatica text-white mb-4">
                    Сделки
                </h2>

                {showAllDealsFallback && (
                    <div className="mb-3 text-zinc-400 text-xs md:text-sm font-pragmatica">
                        За выбранный период сделок нет. Показаны последние сделки из БД.
                    </div>
                )}

                <Table>
                    <TableHeader>
                        <TableRow>
                            <TableHead>Дата</TableHead>
                            <TableHead>Аккаунт</TableHead>
                            <TableHead>Монета</TableHead>
                            <TableHead>PnL</TableHead>
                        </TableRow>
                    </TableHeader>
                    <tbody>
                        {dealsForTable.map((deal) => {
                            const pnl = Number(deal.realized_pnl || 0);
                            const isProfit = pnl >= 0;

                            return (
                                <TableRow key={deal.id || `${deal.closed_at}-${deal.symbol}-${deal.wallet_name}`}>
                                    <TableCell>{formatDate(deal.closed_at)}</TableCell>
                                    <TableCell>{deal.wallet_name || "--"}</TableCell>
                                    <TableCell>{String(deal.symbol || "--").replace("_", "/")}</TableCell>
                                    <TableCell className={isProfit ? "text-lime-400" : "text-red-400"}>
                                        {isProfit ? "+" : ""}
                                        {formatMoney(pnl)}
                                    </TableCell>
                                </TableRow>
                            );
                        })}

                        {!loading && dealsForTable.length === 0 && (
                            <TableRow>
                                <TableCell colSpan={4} className="text-zinc-500 text-center">
                                    Нет сделок за выбранный период
                                </TableCell>
                            </TableRow>
                        )}
                    </tbody>
                </Table>
            </div>
        </div>
    );
};

export default Statistics;
