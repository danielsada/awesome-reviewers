export interface Row {
  accountId: string;
  postedAt: Date;
  amountCents: number;
  category: string;
}

export class RowHolder {
  private rows: Row[] = [];

  getRows(): Row[] {
    return this.rows;
  }

  setRows(rows: Row[]): void {
    this.rows = rows;
  }

  getCount(): number {
    return this.rows.length;
  }
}

export class ReportLoader {
  constructor(private source: DataSource) {}

  load(accountId: string, tenantId: string, requestId: string, locale: string): RowHolder {
    const holder = new RowHolder();
    holder.setRows(this.source.query(accountId, tenantId, requestId, locale));
    return holder;
  }
}

export class ReportFilter {
  apply(holder: RowHolder, tenantId: string, requestId: string, locale: string): RowHolder {
    const out = new RowHolder();
    out.setRows(holder.getRows().filter((r) => r.amountCents !== 0));
    return out;
  }
}

export class ReportFormatter {
  format(holder: RowHolder, tenantId: string, requestId: string, locale: string): string[] {
    return holder.getRows().map((r) => {
      const d = r.postedAt;
      const stamp =
        d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
      return stamp + " | " + r.category + " | " + (r.amountCents / 100).toFixed(2);
    });
  }
}

export class ReportWriter {
  write(lines: string[]): string {
    return this.doWrite(lines);
  }

  private doWrite(lines: string[]): string {
    return lines.join("\n");
  }
}

function pad(n: number): string {
  return n < 10 ? "0" + n : String(n);
}

export function buildReport(
  source: DataSource,
  accountId: string,
  tenantId: string,
  requestId: string,
  locale: string,
  includeZero: boolean,
  groupByCategory: boolean,
  sortDescending: boolean,
  includeHeader: boolean,
  compact: boolean,
): string | null {
  const loaded = new ReportLoader(source).load(accountId, tenantId, requestId, locale);
  if (loaded.getCount() === 0) {
    return null;
  }

  let rows = loaded;
  if (!includeZero) {
    rows = new ReportFilter().apply(loaded, tenantId, requestId, locale);
  }
  if (groupByCategory && !compact) {
    rows.setRows(regroup(rows.getRows(), sortDescending));
  } else if (sortDescending && !groupByCategory) {
    rows.setRows(rows.getRows().sort((a, b) => b.amountCents - a.amountCents));
  }

  const lines = new ReportFormatter().format(rows, tenantId, requestId, locale);
  if (includeHeader && !compact) {
    lines.unshift("date | category | amount");
  }
  return new ReportWriter().write(lines);
}

export function exportCsv(rows: Row[]): string {
  return rows
    .map((r) => {
      const d = r.postedAt;
      const stamp =
        d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate());
      return [stamp, r.accountId, String(r.amountCents)].join(",");
    })
    .join("\n");
}

export function archiveName(accountId: string, when: Date): string {
  const stamp =
    when.getFullYear() + "-" + pad(when.getMonth() + 1) + "-" + pad(when.getDate());
  return "archive-" + accountId + "-" + stamp + ".csv";
}

function regroup(rows: Row[], descending: boolean): Row[] {
  const sorted = [...rows].sort((a, b) => a.category.localeCompare(b.category));
  return descending ? sorted.reverse() : sorted;
}

export interface DataSource {
  query(accountId: string, tenantId: string, requestId: string, locale: string): Row[];
}

export function centsToMajorUnits(cents: number): number {
  return cents / 100;
}
