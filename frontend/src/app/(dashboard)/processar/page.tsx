"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useDropzone } from "react-dropzone";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { Modal } from "@/components/ui/Modal";
import type { Company, JobLogEntry, ProcessingJob } from "@/types";
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  FileText,
  Loader2,
  Upload,
  X,
  XCircle,
} from "lucide-react";
import { cn } from "@/lib/utils";

type Step = "form" | "processing" | "done" | "error";

type DuplicateChoice = "replace" | "keep_both" | "cancel";

type ConflictInfo = {
  tipo: string;
  existingFilename: string;
};

const TIPO_LABELS: Record<string, string> = {
  NORMAL: "Normal (1146)",
  ESPECIAL: "Especial (1173)",
  CESTA_BASICA: "Cesta Básica (1152)",
};

export default function ProcessarPage() {
  const [companies, setCompanies] = useState<Company[]>([]);
  const [selectedCompany, setSelectedCompany] = useState("");
  const [competencia, setCompetencia] = useState(""); // "YYYY-MM"
  const [spedFile, setSpedFile] = useState<File | null>(null);
  const [excelFiles, setExcelFiles] = useState<File[]>([]);
  const [step, setStep] = useState<Step>("form");
  const [job, setJob] = useState<ProcessingJob | null>(null);
  const [polling, setPolling] = useState(false);
  const [jobLogs, setJobLogs] = useState<JobLogEntry[]>([]);
  const [logsOpen, setLogsOpen] = useState(false);
  const [conflict, setConflict] = useState<ConflictInfo | null>(null);
  const conflictResolverRef = useRef<((choice: DuplicateChoice) => void) | null>(null);

  useEffect(() => {
    api.get("/firms/me/companies").then((r) => setCompanies(r.data));
  }, []);

  // Busca o log completo do job (INFO/WARN/ERROR de cada etapa, incluindo
  // uma linha por antecipação da planilha sem correspondência no SPED).
  // Falha silenciosamente — a seção de log só não aparece nesse caso, o
  // resto da tela (stats de sucesso ou mensagem de erro) continua normal.
  const fetchLogs = useCallback(async (jobId: string) => {
    try {
      const r = await api.get(`/jobs/${jobId}/logs`);
      setJobLogs(r.data);
    } catch {
      setJobLogs([]);
    }
  }, []);

  // Poll job status every 3 seconds while processing
  useEffect(() => {
    if (!polling || !job?.id) return;
    const interval = setInterval(async () => {
      try {
        const r = await api.get(`/jobs/${job.id}`);
        setJob(r.data);
        if (r.data.status === "COMPLETED") {
          setStep("done");
          setPolling(false);
          await fetchLogs(r.data.id);
        } else if (r.data.status === "FAILED") {
          setStep("error");
          setPolling(false);
          await fetchLogs(r.data.id);
        }
      } catch {
        clearInterval(interval);
      }
    }, 3000);
    return () => clearInterval(interval);
  }, [polling, job?.id, fetchLogs]);

  const onDropSped = useCallback((files: File[]) => {
    const f = files[0];
    if (!f) return;
    if (!f.name.endsWith(".txt")) {
      toast.error("O arquivo SPED deve ser um .txt");
      return;
    }
    setSpedFile(f);
  }, []);

  // Anexa planilhas à lista local — várias podem coexistir (uma por tipo de
  // antecipação: NORMAL/1146, ESPECIAL/1173, CESTA_BASICA/1152). O tipo só é
  // conhecido depois do upload (o backend lê o título da planilha), então
  // aqui só valida extensão e evita nome repetido na lista.
  const onDropExcel = useCallback((files: File[]) => {
    const valid = files.filter((f) => f.name.match(/\.(xlsx|xls)$/));
    if (valid.length < files.length) {
      toast.error("A planilha deve ser .xlsx ou .xls");
    }
    if (valid.length === 0) return;
    setExcelFiles((prev) => {
      const existingNames = new Set(prev.map((f) => f.name));
      return [...prev, ...valid.filter((f) => !existingNames.has(f.name))];
    });
  }, []);

  const removeExcelFile = useCallback((name: string) => {
    setExcelFiles((prev) => prev.filter((f) => f.name !== name));
  }, []);

  const { getRootProps: spedProps, getInputProps: spedInput, isDragActive: spedDrag } = useDropzone({
    onDrop: onDropSped,
    accept: { "text/plain": [".txt"] },
    maxFiles: 1,
  });

  const { getRootProps: xlProps, getInputProps: xlInput, isDragActive: xlDrag } = useDropzone({
    onDrop: onDropExcel,
    accept: {
      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": [".xlsx"],
      "application/vnd.ms-excel": [".xls"],
    },
    multiple: true,
  });

  const canSubmit = selectedCompany && competencia && spedFile && excelFiles.length > 0;

  // Abre o diálogo de conflito e suspende o fluxo de upload até o usuário
  // escolher — a Promise só resolve quando resolveConflict() é chamado a
  // partir de um clique no diálogo (ver JSX no fim do componente).
  const askConflict = (info: ConflictInfo): Promise<DuplicateChoice> => {
    return new Promise((resolve) => {
      conflictResolverRef.current = resolve;
      setConflict(info);
    });
  };

  const resolveConflict = (choice: DuplicateChoice) => {
    setConflict(null);
    conflictResolverRef.current?.(choice);
    conflictResolverRef.current = null;
  };

  // Envia uma planilha; se o backend acusar tipo duplicado (409), pergunta
  // ao usuário o que fazer e reenvia com on_duplicate conforme a escolha.
  // "cancel" desiste desse arquivo sem lançar erro (próximo arquivo segue).
  const uploadExcelFile = async (jobId: string, file: File) => {
    let onDuplicate: "replace" | "keep_both" | undefined;
    for (;;) {
      const form = new FormData();
      form.append("file", file);
      const url = `/jobs/${jobId}/upload/excel${onDuplicate ? `?on_duplicate=${onDuplicate}` : ""}`;
      try {
        await api.post(url, form, { headers: { "Content-Type": "multipart/form-data" } });
        return;
      } catch (err: unknown) {
        const response = (err as { response?: { status?: number; data?: { detail?: unknown } } })
          ?.response;
        if (response?.status !== 409) throw err;
        const detail = response.data?.detail as { tipo?: string; existing_filename?: string } | undefined;
        const choice = await askConflict({
          tipo: detail?.tipo ?? "?",
          existingFilename: detail?.existing_filename ?? "planilha existente",
        });
        if (choice === "cancel") return;
        onDuplicate = choice;
      }
    }
  };

  const handleSubmit = async () => {
    if (!canSubmit) return;
    setJobLogs([]);
    setLogsOpen(false);
    try {
      const [year, month] = competencia.split("-").map(Number);
      const periodStart = `${year}-${String(month).padStart(2, "0")}-01`;
      const lastDay = new Date(year, month, 0).getDate();
      const periodEnd = `${year}-${String(month).padStart(2, "0")}-${lastDay}`;

      // 1. Create job
      const jobRes = await api.post(`/companies/${selectedCompany}/jobs`, {
        period_start: periodStart,
        period_end: periodEnd,
      });
      const newJob: ProcessingJob = jobRes.data;
      setJob(newJob);

      // 2. Upload SPED
      const spedForm = new FormData();
      spedForm.append("file", spedFile!);
      await api.post(`/jobs/${newJob.id}/upload/sped`, spedForm, {
        headers: { "Content-Type": "multipart/form-data" },
      });

      // 3. Upload das planilhas (uma chamada por arquivo, em sequência —
      // conflitos de tipo duplicado pausam aqui até o usuário decidir)
      for (const f of excelFiles) {
        await uploadExcelFile(newJob.id, f);
      }

      // 4. Start processing
      await api.post(`/jobs/${newJob.id}/process`);

      setStep("processing");
      setPolling(true);
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      const msg = typeof detail === "string" ? detail : "Erro ao iniciar processamento";
      toast.error(msg);
    }
  };

  const handleDownload = async () => {
    if (!job) return;
    // Abre a aba já no clique (síncrono) e só depois navega pra URL real —
    // window.open() chamado após o await do fetch perde o "user activation"
    // do clique, e a maioria dos navegadores bloqueia isso como pop-up
    // silenciosamente (sem lançar erro), deixando o botão parecer travado.
    const popup = window.open("", "_blank");
    try {
      const r = await api.get(`/jobs/${job.id}/download`);
      if (popup) {
        popup.location.href = r.data.url;
      } else {
        toast.error("Pop-up bloqueado pelo navegador. Permita pop-ups para este site e tente de novo.");
      }
    } catch {
      popup?.close();
      toast.error("Erro ao obter link de download");
    }
  };

  const handleDownloadLog = () => {
    if (!job || jobLogs.length === 0) return;
    const text = jobLogs.map(formatLogLine).join("\n");
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `log_job_${job.id.slice(0, 8)}.txt`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="p-8 max-w-3xl">
      <h1 className="text-2xl font-bold text-gray-900 mb-2">Processar SPED ICMS</h1>
      <p className="text-gray-500 mb-8">
        Faça upload do arquivo SPED e da planilha SEFA-PA para inserir automaticamente os registros
        de antecipação de ICMS.
      </p>

      {step === "form" && (
        <div className="space-y-6">
          {/* Company + Period */}
          <div className="bg-white rounded-xl border border-gray-200 p-6 space-y-4">
            <h2 className="font-semibold text-gray-800">1. Selecione a empresa e competência</h2>
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Empresa</label>
                <select
                  value={selectedCompany}
                  onChange={(e) => setSelectedCompany(e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:outline-none"
                >
                  <option value="">Selecione...</option>
                  {companies.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-1">Competência</label>
                <input
                  type="month"
                  value={competencia}
                  onChange={(e) => setCompetencia(e.target.value)}
                  className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:outline-none"
                />
              </div>
            </div>
          </div>

          {/* File uploads */}
          <div className="bg-white rounded-xl border border-gray-200 p-6 space-y-4">
            <h2 className="font-semibold text-gray-800">2. Faça upload dos arquivos</h2>

            <DropZone
              rootProps={spedProps()}
              inputProps={spedInput()}
              isDragActive={spedDrag}
              file={spedFile}
              label="Arquivo SPED EFD ICMS/IPI"
              hint=".txt gerado pelo sistema fiscal"
              icon="📄"
            />

            <div
              {...xlProps()}
              className={cn(
                "border-2 border-dashed rounded-lg p-6 text-center cursor-pointer transition-colors",
                xlDrag
                  ? "border-blue-500 bg-blue-50"
                  : excelFiles.length > 0
                  ? "border-green-400 bg-green-50"
                  : "border-gray-300 hover:border-blue-400 hover:bg-gray-50"
              )}
            >
              <input {...xlInput()} />
              <div className="text-3xl mb-2">📊</div>
              <p className="font-medium text-sm text-gray-700">Planilha(s) de Antecipações SEFA-PA</p>
              <p className="text-xs text-gray-400 mt-1">
                .xlsx ou .xls baixado do portal SEFA-PA — uma por tipo (Normal/Especial/Cesta
                Básica), clique ou arraste aqui
              </p>
            </div>

            {excelFiles.length > 0 && (
              <ul className="space-y-1.5">
                {excelFiles.map((f) => (
                  <li
                    key={f.name}
                    className="flex items-center justify-between gap-2 bg-green-50 border border-green-200 rounded-lg px-3 py-2 text-sm"
                  >
                    <span className="text-green-700 font-medium truncate">{f.name}</span>
                    <button
                      onClick={() => removeExcelFile(f.name)}
                      className="text-gray-400 hover:text-red-600 transition-colors shrink-0"
                      aria-label={`Remover ${f.name}`}
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Checklist */}
          <div className="bg-gray-50 rounded-xl border border-gray-200 p-4 text-sm space-y-2">
            <CheckItem ok={!!selectedCompany} label={`Empresa: ${companies.find(c => c.id === selectedCompany)?.name ?? "—"}`} />
            <CheckItem ok={!!competencia} label={`Competência: ${competencia || "—"}`} />
            <CheckItem ok={!!spedFile} label={`SPED: ${spedFile?.name ?? "—"}`} />
            <CheckItem
              ok={excelFiles.length > 0}
              label={
                excelFiles.length > 0
                  ? `Planilha(s): ${excelFiles.map((f) => f.name).join(", ")}`
                  : "Planilha(s): —"
              }
            />
          </div>

          <button
            onClick={handleSubmit}
            disabled={!canSubmit}
            className="w-full flex items-center justify-center gap-2 bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white font-semibold py-3 px-6 rounded-xl transition"
          >
            <Upload className="w-5 h-5" />
            Iniciar Processamento
          </button>
        </div>
      )}

      {step === "processing" && (
        <div className="bg-white rounded-xl border border-gray-200 p-12 text-center space-y-4">
          <Loader2 className="w-12 h-12 text-blue-600 animate-spin mx-auto" />
          <p className="text-lg font-semibold text-gray-800">Processando...</p>
          <p className="text-gray-500 text-sm">
            O sistema está inserindo os registros de antecipação no seu arquivo SPED.
            Isso pode levar alguns instantes.
          </p>
        </div>
      )}

      {step === "done" && job && (
        <div className="bg-white rounded-xl border border-green-200 p-8 space-y-6">
          <div className="flex items-center gap-3">
            <CheckCircle2 className="w-8 h-8 text-green-600" />
            <div>
              <p className="text-lg font-bold text-gray-900">Processamento concluído!</p>
              <p className="text-sm text-gray-500">Seu arquivo SPED está pronto para download.</p>
            </div>
          </div>

          <div className="grid grid-cols-3 gap-4 text-center text-sm">
            <Stat label="NFs encontradas" value={job.nfs_found ?? 0} />
            <Stat label="Antecipações vinculadas" value={job.anticipations_matched ?? 0} />
            <Stat label="Registros C197 inseridos" value={job.c197_records_inserted ?? 0} />
          </div>

          <button
            onClick={handleDownload}
            className="w-full flex items-center justify-center gap-2 bg-green-600 hover:bg-green-700 text-white font-semibold py-3 px-6 rounded-xl transition"
          >
            <Download className="w-5 h-5" />
            Baixar SPED Processado
          </button>

          {jobLogs.length > 0 && (
            <div className="border-t border-gray-100 pt-4 space-y-3">
              <div className="flex items-center justify-between">
                <button
                  onClick={() => setLogsOpen((o) => !o)}
                  className="flex items-center gap-1 text-sm font-medium text-gray-600 hover:text-gray-900"
                >
                  {logsOpen ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                  Ver log completo do processamento
                </button>
                <button
                  onClick={handleDownloadLog}
                  className="flex items-center gap-1 text-xs font-medium text-gray-500 hover:text-gray-800"
                >
                  <FileText className="w-3.5 h-3.5" />
                  Baixar log (.txt)
                </button>
              </div>
              {logsOpen && <LogList entries={jobLogs} />}
            </div>
          )}
        </div>
      )}

      {step === "error" && job && (
        <div className="bg-white rounded-xl border border-red-200 p-8 space-y-4">
          <div className="flex items-center gap-3">
            <XCircle className="w-8 h-8 text-red-600" />
            <div>
              <p className="text-lg font-bold text-gray-900">Erro no processamento</p>
              <p className="text-sm text-gray-500">{job.error_message}</p>
            </div>
          </div>

          {jobLogs.length > 0 && (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <p className="text-sm font-medium text-gray-600">Log completo do processamento</p>
                <button
                  onClick={handleDownloadLog}
                  className="flex items-center gap-1 text-xs font-medium text-gray-500 hover:text-gray-800"
                >
                  <FileText className="w-3.5 h-3.5" />
                  Baixar log (.txt)
                </button>
              </div>
              <LogList entries={jobLogs} />
            </div>
          )}

          <button
            onClick={() => setStep("form")}
            className="bg-gray-100 hover:bg-gray-200 text-gray-700 font-medium py-2 px-4 rounded-lg text-sm transition"
          >
            Tentar novamente
          </button>
        </div>
      )}

      <Modal
        open={!!conflict}
        onClose={() => resolveConflict("cancel")}
        title="Planilha duplicada"
      >
        {conflict && (
          <div className="space-y-4">
            <p className="text-sm text-gray-600">
              Já existe uma planilha do tipo{" "}
              <span className="font-semibold text-gray-800">
                {TIPO_LABELS[conflict.tipo] ?? conflict.tipo}
              </span>{" "}
              anexada (<span className="font-medium">{conflict.existingFilename}</span>). O que
              deseja fazer com a nova?
            </p>
            <div className="flex flex-col gap-2">
              <button
                onClick={() => resolveConflict("replace")}
                className="w-full bg-blue-600 hover:bg-blue-700 text-white font-medium py-2.5 px-4 rounded-lg text-sm transition"
              >
                Substituir a anterior
              </button>
              <button
                onClick={() => resolveConflict("keep_both")}
                className="w-full bg-gray-100 hover:bg-gray-200 text-gray-700 font-medium py-2.5 px-4 rounded-lg text-sm transition"
              >
                Manter as duas (valores somados)
              </button>
              <button
                onClick={() => resolveConflict("cancel")}
                className="w-full text-gray-500 hover:text-gray-700 font-medium py-2 px-4 rounded-lg text-sm transition"
              >
                Cancelar este arquivo
              </button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}

function DropZone({
  rootProps,
  inputProps,
  isDragActive,
  file,
  label,
  hint,
  icon,
}: {
  rootProps: object;
  inputProps: object;
  isDragActive: boolean;
  file: File | null;
  label: string;
  hint: string;
  icon: string;
}) {
  return (
    <div
      {...rootProps}
      className={cn(
        "border-2 border-dashed rounded-lg p-6 text-center cursor-pointer transition-colors",
        isDragActive
          ? "border-blue-500 bg-blue-50"
          : file
          ? "border-green-400 bg-green-50"
          : "border-gray-300 hover:border-blue-400 hover:bg-gray-50"
      )}
    >
      <input {...inputProps} />
      <div className="text-3xl mb-2">{icon}</div>
      <p className="font-medium text-sm text-gray-700">{label}</p>
      {file ? (
        <p className="text-xs text-green-600 mt-1 font-medium">{file.name}</p>
      ) : (
        <p className="text-xs text-gray-400 mt-1">{hint} — clique ou arraste aqui</p>
      )}
    </div>
  );
}

function CheckItem({ ok, label }: { ok: boolean; label: string }) {
  return (
    <div className="flex items-center gap-2">
      <span className={ok ? "text-green-600" : "text-gray-300"}>
        {ok ? "✓" : "○"}
      </span>
      <span className={ok ? "text-gray-700" : "text-gray-400"}>{label}</span>
    </div>
  );
}

function formatLogLine(entry: JobLogEntry): string {
  const time = new Date(entry.created_at).toLocaleTimeString("pt-BR", { hour12: false });
  return `[${time}] ${entry.level.padEnd(5)} ${entry.message}`;
}

function LogList({ entries }: { entries: JobLogEntry[] }) {
  return (
    <div className="max-h-64 overflow-y-auto rounded-lg bg-gray-50 border border-gray-200 p-3 font-mono text-xs space-y-1">
      {entries.map((entry, i) => (
        <div
          key={i}
          className={cn(
            entry.level === "ERROR"
              ? "text-red-600"
              : entry.level === "WARN"
              ? "text-amber-600"
              : "text-gray-500"
          )}
        >
          {formatLogLine(entry)}
        </div>
      ))}
    </div>
  );
}

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div className="bg-gray-50 rounded-lg p-3">
      <p className="text-2xl font-bold text-gray-900">{value}</p>
      <p className="text-xs text-gray-500 mt-0.5">{label}</p>
    </div>
  );
}
