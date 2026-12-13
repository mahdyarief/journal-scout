import { useState } from "react";
import { EXPORT_FORMATS, exportPapers } from "../lib/api";
import type { ExportFormat } from "../lib/api";
import type { Paper } from "../lib/types";
import { Button, Select } from "./ui";

const EXTENSIONS: Record<ExportFormat, string> = {
  bibtex: "bib",
  ris: "ris",
  csv: "csv",
  json: "json",
  endnote: "txt",
  isi: "txt",
  csv_header: "csv",
  apa: "txt",
  chicago: "txt",
  harvard: "txt",
  vancouver: "txt",
  mla: "txt",
  csiro: "txt",
  csv_bom: "csv",
  xls: "xls",
  csv_plain: "csv",
  xls_plain: "xls",
};

function saveText(text: string, filename: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    URL.revokeObjectURL(url);
  }
}

export function ExportMenu({
  papers,
  selectedCount = 0,
  totalCount = 0,
}: {
  papers: Paper[];
  selectedCount?: number;
  totalCount?: number;
}) {
  const [format, setFormat] = useState<ExportFormat>("bibtex");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [preview, setPreview] = useState<string | null>(null);

  const disabled = busy || papers.length === 0;
  const scope =
    selectedCount > 0
      ? `${selectedCount} selected`
      : totalCount > 0
        ? `all ${totalCount}`
        : `${papers.length}`;

  async function handleDownload() {
    setBusy(true);
    setMessage(null);
    setFailed(false);
    try {
      const text = await exportPapers(papers, format);
      saveText(text, `papers.${EXTENSIONS[format]}`);
      setMessage(`Downloaded ${format} (${scope})`);
    } catch (exc) {
      setFailed(true);
      setMessage(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  }

  async function handleCopy() {
    setBusy(true);
    setMessage(null);
    setFailed(false);
    try {
      const text = await exportPapers(papers, format);
      await navigator.clipboard.writeText(text);
      setMessage(`Copied ${format}`);
    } catch {
      setFailed(true);
      setMessage("Copy failed. Use Download instead");
    } finally {
      setBusy(false);
    }
  }

  async function handleDetails() {
    setBusy(true);
    setMessage(null);
    setFailed(false);
    try {
      const text = await exportPapers(papers, format);
      setPreview(text);
      setMessage(`Preview of ${format} (${scope})`);
    } catch (exc) {
      setFailed(true);
      setMessage(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-1.5">
        <Select
          value={format}
          onValueChange={(next) => {
            setFormat(next as ExportFormat);
            setPreview(null);
          }}
          disabled={disabled}
          aria-label="Export format"
          options={EXPORT_FORMATS.map((format) => [format, format])}
        />
        <Button onClick={handleDownload} disabled={disabled}>
          {busy ? "Working…" : "Download"}
        </Button>
        <Button variant="ghost" onClick={handleCopy} disabled={disabled}>
          Copy
        </Button>
        <Button variant="ghost" onClick={handleDetails} disabled={disabled}>
          Details
        </Button>
        {message && (
          <span className={failed ? "text-xs text-red-800" : "text-xs text-muted-foreground"}>
            {message}
          </span>
        )}
      </div>
      {preview !== null && (
        <div className="code-block">
          <div className="flex items-center justify-between border-b border-border px-2 py-1">
            <span className="text-xs text-muted-foreground">
              {format} preview · {preview.length} chars
            </span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setPreview(null)}
              className="text-xs text-muted-foreground hover:text-foreground"
            >
              Close
            </Button>
          </div>
          <pre className="scroll-thin max-h-56 overflow-auto whitespace-pre-wrap px-2 py-1.5 text-xs text-foreground">
            {preview || "(empty output)"}
          </pre>
        </div>
      )}
    </div>
  );
}
