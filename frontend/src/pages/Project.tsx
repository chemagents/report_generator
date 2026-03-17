import { useEffect, useState, useCallback } from "react";
import { useParams } from "react-router-dom";
import ModelSelector from "../components/ModelSelector";
import SafeMarkdown from "../components/SafeMarkdown";
import * as api from "../api";

interface ResultArtifactData {
  id: number;
  artifact_kind: string;
  mime_type: string;
  storage_path: string | null;
  checksum: string | null;
}

interface SourceQcIssue {
  code: string;
  severity: string;
  message: string;
}

interface SourceQcData {
  version: string;
  recommended_status: string;
  topic_relevance_status: string;
  summary: string[];
  issues: SourceQcIssue[];
  checks: Record<string, number | string | string[] | number[]>;
}

interface SourceReviewData {
  version: string;
  source_quality_status: string;
  topic_relevance_status: string;
  note: string;
}

interface ResultData {
  id: number;
  source_type: string;
  source_url: string | null;
  original_artifact_path: string | null;
  mime_type: string | null;
  checksum: string | null;
  archive_path: string | null;
  archive_status: string;
  archive_retryable: boolean;
  citation_extraction_status: string;
  topic_relevance_status: string;
  source_quality_status: string;
  source_qc: SourceQcData | null;
  source_review: SourceReviewData | null;
  ingestion_warnings: string[];
  artifacts: ResultArtifactData[];
}

interface QuestionData {
  id: number;
  round: number;
  question_text: string;
  status: string;
  excluded: boolean;
  draft_url: string;
  results: ResultData[];
}

interface ReportData {
  id: number;
  version: number;
  score: number | null;
  score_details: Record<string, unknown> | null;
}

interface QcResultData {
  id: number;
  check_type: string;
  status: string;
  details: Record<string, unknown> | null;
  created_at: string | null;
}

interface LoadedReportData {
  content: string;
  supplement_content: string;
  word_count: number;
  version: number;
  latest_report_qc: QcResultData | null;
  qc_results: QcResultData[];
}

interface ReportListItem {
  id: number;
  version: number;
  score: number | null;
  latest_qc_status: string | null;
  word_count: number;
  created_at: string | null;
}

interface ProjectData {
  id: number;
  title: string;
  theme_question: string;
  status: string;
  outline: { id: number; content: string } | null;
  questions: QuestionData[];
  reports: ReportData[];
}

type Step = "outline" | "questions" | "research" | "report";

export default function Project() {
  const { id } = useParams<{ id: string }>();
  const projectId = Number(id);

  const [project, setProject] = useState<ProjectData | null>(null);
  const [model, setModel] = useState(() => localStorage.getItem("selectedModel") || "");
  const [loading, setLoading] = useState("");
  const [error, setError] = useState("");
  const [outline, setOutline] = useState("");
  const [report, setReport] = useState<LoadedReportData | null>(null);
  const [scoreData, setScoreData] = useState<Record<string, unknown> | null>(null);
  const [urls, setUrls] = useState<Record<number, string>>({});
  const [pasteTexts, setPasteTexts] = useState<Record<number, string>>({});
  const [showPaste, setShowPaste] = useState<Record<number, boolean>>({});
  const [questionCount, setQuestionCount] = useState(6);
  const [reviewNotes, setReviewNotes] = useState<Record<number, string>>({});

  // Synthesis options
  const [synthesisComments, setSynthesisComments] = useState("");
  const [excludedQuestions, setExcludedQuestions] = useState<Set<number>>(new Set());
  const [excludedLoaded, setExcludedLoaded] = useState(false);

  // Critique (shown after draft generation, editable before revision)
  const [critique, setCritique] = useState("");
  const [showCritique, setShowCritique] = useState(false);

  // Persist model selection
  useEffect(() => {
    if (model) localStorage.setItem("selectedModel", model);
    else localStorage.removeItem("selectedModel");
  }, [model]);


  // Report library
  const [reportList, setReportList] = useState<ReportListItem[]>([]);
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);

  const load = useCallback(async () => {
    const data = await api.getProject(projectId);
    setProject(data);
    if (data.outline) setOutline(data.outline.content);
    // Initialize excluded set and draft URLs from DB on first load
    if (!excludedLoaded && data.questions.length > 0) {
      setExcludedQuestions(new Set(data.questions.filter((q: QuestionData) => q.excluded).map((q: QuestionData) => q.id)));
      const drafts: Record<number, string> = {};
      for (const q of data.questions) {
        if (q.draft_url) drafts[q.id] = q.draft_url;
      }
      setUrls((prev) => ({ ...drafts, ...prev }));
      setExcludedLoaded(true);
    }
  }, [projectId, excludedLoaded]);

  const loadReportList = useCallback(async () => {
    try {
      const list = await api.listReports(projectId);
      setReportList(list);
    } catch {
      // no reports yet
    }
  }, [projectId]);

  const applyLoadedReport = useCallback((res: Record<string, unknown>) => {
    setReport({
      content: String(res.content || ""),
      supplement_content: String(res.supplement_content || ""),
      word_count: Number(res.word_count || 0),
      version: Number(res.version || 0),
      latest_report_qc: (res.latest_report_qc as QcResultData | null) || null,
      qc_results: (res.qc_results as QcResultData[] | undefined) || [],
    });
    if (res.critique) {
      setCritique(String(res.critique));
      setShowCritique(true);
    } else {
      setCritique("");
      setShowCritique(false);
    }
    if (res.score_details && !(res.score_details as Record<string, unknown>).critique) {
      setScoreData(res.score_details as Record<string, unknown>);
    } else {
      setScoreData(null);
    }
  }, []);

  const loadReportVersion = useCallback(async (version?: number) => {
    const res = await api.getReport(projectId, version);
    applyLoadedReport(res as Record<string, unknown>);
    setSelectedVersion(Number(res.version));
  }, [applyLoadedReport, projectId]);

  useEffect(() => { load(); loadReportList(); }, [load, loadReportList]);

  const currentStep = (): Step => {
    if (!project) return "outline";
    if (!project.outline) return "outline";
    if (project.questions.length === 0) return "questions";
    const allAnswered = project.questions.every((q) => q.status === "answered");
    if (!allAnswered) return "research";
    return "report";
  };

  const formatSourceLabel = (result: ResultData) => {
    if (result.source_type === "scraped_url") return "Shared URL";
    if (result.source_type === "pasted_text") return "Pasted text";
    if (result.source_type === "uploaded_docx") return `DOCX: ${result.source_url || "upload"}`;
    if (result.source_type === "uploaded_md") return `Markdown: ${result.source_url || "upload"}`;
    if (result.source_type === "uploaded_text") return `Text: ${result.source_url || "upload"}`;
    return result.source_url || result.source_type;
  };

  const formatStatus = (value: string) => value.replace(/_/g, " ");

  const handleExport = (kind: "pdf" | "docx" | "md" | "supplement-pdf" | "supplement-docx" | "supplement-md") => {
    const version = selectedVersion ?? undefined;
    const url =
      kind === "pdf"
        ? api.exportPdfUrl(projectId, version, exportDraft)
        : kind === "docx"
          ? api.exportDocxUrl(projectId, version, exportDraft)
          : kind === "md"
            ? api.exportMdUrl(projectId, version, exportDraft)
            : kind === "supplement-pdf"
              ? api.exportSupplementPdfUrl(projectId, version)
              : kind === "supplement-docx"
                ? api.exportSupplementDocxUrl(projectId, version)
                : api.exportSupplementMdUrl(projectId, version);
    const link = document.createElement("a");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => {
      loadReportVersion(version).catch(() => {});
      loadReportList().catch(() => {});
    }, 900);
  };

  const handleRunSourceQc = async () => {
    setLoading("source-qc");
    setError("");
    try {
      await api.runProjectSourceQc(projectId);
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleRunReportQc = async () => {
    setLoading("report-qc");
    setError("");
    try {
      const res = await api.runReportQc(projectId, selectedVersion ?? undefined);
      await loadReportVersion(Number(res.version));
      await loadReportList();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleReviewResult = async (resultId: number, status: string) => {
    setLoading(`review-${resultId}-${status}`);
    setError("");
    try {
      await api.reviewResearchResult(resultId, status, status, reviewNotes[resultId] || "");
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleRetryArchive = async (resultId: number) => {
    setLoading(`retry-archive-${resultId}`);
    setError("");
    try {
      await api.retryResearchArchive(resultId);
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const toggleQuestion = async (qId: number) => {
    const nowExcluded = !excludedQuestions.has(qId);
    setExcludedQuestions((prev) => {
      const next = new Set(prev);
      if (nowExcluded) next.add(qId);
      else next.delete(qId);
      return next;
    });
    try {
      await api.toggleQuestionExcluded(qId, nowExcluded);
    } catch {
      // revert on error
      setExcludedQuestions((prev) => {
        const next = new Set(prev);
        if (nowExcluded) next.delete(qId);
        else next.add(qId);
        return next;
      });
    }
  };

  const handleDeleteQuestion = async (qId: number) => {
    if (!confirm("Delete this question and its research results?")) return;
    setError("");
    try {
      await api.deleteQuestion(qId);
      setExcludedQuestions((prev) => {
        const next = new Set(prev);
        next.delete(qId);
        return next;
      });
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    }
  };

  const handleGenerateOutline = async () => {
    setLoading("outline");
    setError("");
    try {
      const res = await api.generateOutline(projectId, model || undefined);
      setOutline(res.content);
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleGenerateQuestions = async () => {
    setLoading("questions");
    setError("");
    try {
      await api.generateQuestions(projectId, model || undefined, questionCount);
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleScrape = async (questionId: number) => {
    const url = urls[questionId];
    if (!url?.trim()) return;
    setLoading(`scrape-${questionId}`);
    setError("");
    try {
      await api.scrapeResearch(questionId, url.trim());
      setUrls((p) => ({ ...p, [questionId]: "" }));
      await api.saveDraftUrl(questionId, "");
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleUrlChange = (questionId: number, value: string) => {
    setUrls((p) => ({ ...p, [questionId]: value }));
  };

  const handleUrlBlur = (questionId: number) => {
    const url = urls[questionId] ?? "";
    api.saveDraftUrl(questionId, url).catch(() => {});
  };

  const handlePaste = async (questionId: number) => {
    const text = pasteTexts[questionId];
    if (!text?.trim()) return;
    setLoading(`paste-${questionId}`);
    setError("");
    try {
      await api.pasteResearch(questionId, text.trim());
      setPasteTexts((p) => ({ ...p, [questionId]: "" }));
      setShowPaste((p) => ({ ...p, [questionId]: false }));
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleUpload = async (questionId: number, file: File) => {
    setLoading(`upload-${questionId}`);
    setError("");
    try {
      await api.uploadResearch(questionId, file);
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleSynthesize = async () => {
    setLoading("synthesize");
    setError("");
    setCritique("");
    setShowCritique(false);
    try {
      const res = await api.synthesizeReport(
        projectId,
        model || undefined,
        synthesisComments,
        [...excludedQuestions],
      );
      await load();
      await loadReportList();
      await loadReportVersion(res.version);
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleRevise = async () => {
    setLoading("revise");
    setError("");
    try {
      const res = await api.reviseReport(
        projectId,
        critique,
        model || undefined,
        synthesisComments,
      );
      await load();
      await loadReportList();
      await loadReportVersion(res.version);
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleScore = async () => {
    setLoading("score");
    setError("");
    try {
      const res = await api.scoreReport(projectId, model || undefined);
      setScoreData(res);
      await load();
      await loadReportList();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleRefine = async () => {
    setLoading("refine");
    setError("");
    try {
      await api.refineReport(projectId, model || undefined);
      await load();
    } catch (e: unknown) {
      setError((e as Error).message);
    } finally {
      setLoading("");
    }
  };

  const handleSelectVersion = async (version: number) => {
    setSelectedVersion(version);
    try {
      await loadReportVersion(version);
    } catch {
      // ignore
    }
  };

  // Load latest report on mount
  useEffect(() => {
    loadReportVersion().catch(() => {});
  }, [loadReportVersion]);

  if (!project) return <div className="page">Loading...</div>;

  const step = currentStep();
  const answeredCount = project.questions.filter((q) => q.status === "answered").length;
  const rounds = [...new Set(project.questions.map((q) => q.round))].sort();
  const isSynthesizing = loading === "synthesize" || loading === "revise";
  const scoreDimensions = scoreData?.dimensions as Record<string, number> | undefined;
  const scoreGaps = scoreData?.gaps as string[] | undefined;
  const includedQuestionsForSynthesis = project.questions.filter((q) => !excludedQuestions.has(q.id));
  const includedResults = includedQuestionsForSynthesis.flatMap((q) => q.results);
  const qaCounts = includedResults.reduce<Record<string, number>>((acc, result) => {
    const key = result.source_quality_status || "unreviewed";
    acc[key] = (acc[key] || 0) + 1;
    return acc;
  }, {});
  const blockedQuestionIds = includedQuestionsForSynthesis
    .filter((q) => q.results.length > 0 && !q.results.some((r) => ["accepted", "warning"].includes(r.source_quality_status)))
    .map((q) => q.id);
  const readySourceCount = includedResults.filter((result) => ["accepted", "warning"].includes(result.source_quality_status)).length;
  const latestReportQc = report?.latest_report_qc || null;
  const latestReportQcStatus = latestReportQc?.status || null;
  const latestReportQcDetails = latestReportQc?.details as Record<string, unknown> | null;
  const latestReportQcMetrics = latestReportQcDetails?.metrics as Record<string, unknown> | undefined;
  const latestReportQcChecks = (latestReportQcDetails?.checks as Array<Record<string, unknown>> | undefined) || [];
  const blockingChecks = (latestReportQcDetails?.blocking_checks as Array<Record<string, unknown>> | undefined) || [];
  const exportDraft = latestReportQcStatus === "failed";

  return (
    <div className="page">
      <div className="header-row">
        <div>
          <h1>{project.title}</h1>
          <p className="theme">{project.theme_question}</p>
        </div>
        <div className="model-select">
          <label>Model:</label>
          <ModelSelector value={model} onChange={setModel} />
        </div>
      </div>

      {error && (
        <div className="error-toast" onClick={() => setError("")}>
          <span>{error}</span>
          <button className="error-toast-close">&times;</button>
        </div>
      )}

      {/* Step 1: Outline */}
      <div className={`card ${step === "outline" ? "active" : ""}`}>
        <h2>1. Report Outline</h2>
        {outline ? (
          <>
            <div className="markdown-content outline-content">
              <SafeMarkdown>{outline}</SafeMarkdown>
            </div>
            <div className="btn-row">
              {project.questions.length === 0 && (
                <label>
                  Questions:
                  <select
                    value={questionCount}
                    onChange={(e) => setQuestionCount(Number(e.target.value))}
                    disabled={!!loading}
                    style={{ marginLeft: 8 }}
                  >
                    {[3, 4, 5, 6, 7, 8, 9, 10, 12].map((count) => (
                      <option key={count} value={count}>
                        {count}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <button onClick={handleGenerateOutline} disabled={!!loading}>
                {loading === "outline" ? "Regenerating..." : "Regenerate Outline"}
              </button>
              {project.questions.length === 0 && (
                <button className="btn-primary" onClick={handleGenerateQuestions} disabled={!!loading}>
                  {loading === "questions" ? "Generating..." : "Generate Research Questions"}
                </button>
              )}
            </div>
          </>
        ) : (
          <button className="btn-primary" onClick={handleGenerateOutline} disabled={!!loading}>
            {loading === "outline" ? "Generating..." : "Generate Outline"}
          </button>
        )}
      </div>

      {/* Step 2-3: Research Questions */}
      {project.questions.length > 0 && (
        <div className={`card ${step === "research" ? "active" : ""}`}>
          <h2>2. Deep Research ({answeredCount}/{project.questions.length} answered)</h2>
          <p className="hint">
            Copy each question into ChatGPT/Claude/Gemini Deep Research, then provide the
            result via URL, file upload, or paste. Use checkboxes to include/exclude from synthesis.
          </p>

          {rounds.map((round) => (
            <div key={round}>
              {rounds.length > 1 && <h3>Round {round}</h3>}
              {project.questions
                .filter((q) => q.round === round)
                .map((q) => (
                  <div key={q.id} className={`question-card ${q.status} ${excludedQuestions.has(q.id) ? "excluded" : ""}`}>
                    <div className="question-header">
                      <label className="toggle-checkbox" title="Include in synthesis">
                        <input
                          type="checkbox"
                          checked={!excludedQuestions.has(q.id)}
                          onChange={() => toggleQuestion(q.id)}
                        />
                      </label>
                      <span className={`badge badge-${q.status}`}>{q.status}</span>
                      <p className="question-text">{q.question_text}</p>
                      <button
                        className="btn-sm"
                        onClick={() => navigator.clipboard.writeText(q.question_text)}
                      >
                        Copy
                      </button>
                      <button
                        className="btn-sm btn-danger"
                        onClick={() => handleDeleteQuestion(q.id)}
                        title="Delete question"
                      >
                        ✕
                      </button>
                    </div>

                    <div className="research-input">
                      {q.results.length > 0 && (
                        <p className="hint">Add another supporting source if this question needs more evidence.</p>
                      )}
                      <div className="input-methods">
                        <div className="input-row">
                          <input
                            placeholder="Paste shared conversation URL..."
                            value={urls[q.id] || ""}
                            onChange={(e) => handleUrlChange(q.id, e.target.value)}
                            onBlur={() => handleUrlBlur(q.id)}
                          />
                          <button
                            onClick={() => handleScrape(q.id)}
                            disabled={!!loading || !urls[q.id]?.trim()}
                          >
                            {loading === `scrape-${q.id}` ? "Scraping..." : q.results.length > 0 ? "Add shared URL" : "Scrape"}
                          </button>
                        </div>
                        <div className="input-row">
                          <label className="file-upload">
                            Upload .md, .txt, or .docx
                            <input
                              type="file"
                              accept=".md,.txt,.markdown,.docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                              onChange={(e) => {
                                const f = e.target.files?.[0];
                                if (f) handleUpload(q.id, f);
                              }}
                            />
                          </label>
                          {loading === `upload-${q.id}` && <span>Uploading...</span>}
                          <button
                            className="btn-sm"
                            onClick={() => setShowPaste((p) => ({ ...p, [q.id]: !p[q.id] }))}
                          >
                            {showPaste[q.id] ? "Hide paste" : "Paste text"}
                          </button>
                        </div>
                        {showPaste[q.id] && (
                          <div className="paste-area">
                            <textarea
                              placeholder="Paste the full deep research response here..."
                              value={pasteTexts[q.id] || ""}
                              onChange={(e) => setPasteTexts((p) => ({ ...p, [q.id]: e.target.value }))}
                              rows={6}
                            />
                            <button
                              className="btn-primary"
                              onClick={() => handlePaste(q.id)}
                              disabled={loading === `paste-${q.id}` || !pasteTexts[q.id]?.trim()}
                            >
                              {loading === `paste-${q.id}` ? "Saving..." : "Submit pasted text"}
                            </button>
                          </div>
                        )}
                      </div>
                    </div>

                    {q.results && q.results.length > 0 && (
                      <div className="results-summary">
                        {q.results.map((r) => (
                          <div key={r.id} className="result-badge">
                            <strong>{formatSourceLabel(r)}</strong>
                            <span> | qa: {formatStatus(r.source_quality_status)}</span>
                            <span> | relevance: {formatStatus(r.topic_relevance_status)}</span>
                            <span> | archive: {r.archive_status}</span>
                            <span> | citations: {r.citation_extraction_status}</span>
                            {r.original_artifact_path && <span> | raw artifact saved</span>}
                            {r.artifacts.length > 0 && <span> | artifacts: {r.artifacts.length}</span>}
                            {r.source_qc?.summary?.length ? (
                              <span> | auto QA: {r.source_qc.summary.slice(0, 2).join("; ")}</span>
                            ) : null}
                            {r.source_review?.note ? <span> | review: {r.source_review.note}</span> : null}
                            {r.ingestion_warnings.length > 0 && (
                              <span> | warnings: {r.ingestion_warnings.join(", ")}</span>
                            )}
                            {r.archive_retryable && (
                              <button
                                className="btn-sm"
                                onClick={() => handleRetryArchive(r.id)}
                                disabled={loading === `retry-archive-${r.id}`}
                                style={{ marginLeft: 8 }}
                              >
                                {loading === `retry-archive-${r.id}` ? "Retrying archive..." : "Retry archive"}
                              </button>
                            )}
                            <div className="input-row" style={{ marginTop: 8 }}>
                              <input
                                placeholder="Optional review note"
                                value={reviewNotes[r.id] || ""}
                                onChange={(e) => setReviewNotes((prev) => ({ ...prev, [r.id]: e.target.value }))}
                              />
                              <button
                                className="btn-sm"
                                onClick={() => handleReviewResult(r.id, "accepted")}
                                disabled={loading === `review-${r.id}-accepted`}
                              >
                                Accept
                              </button>
                              <button
                                className="btn-sm"
                                onClick={() => handleReviewResult(r.id, "needs_review")}
                                disabled={loading === `review-${r.id}-needs_review`}
                              >
                                Needs review
                              </button>
                              <button
                                className="btn-sm btn-danger"
                                onClick={() => handleReviewResult(r.id, "rejected")}
                                disabled={loading === `review-${r.id}-rejected`}
                              >
                                Reject
                              </button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
            </div>
          ))}
        </div>
      )}

      {/* Step 4: Report */}
      {answeredCount > 0 && (
        <div className={`card ${step === "report" ? "active" : ""}`}>
          <h2>3. Report Synthesis</h2>

          <div className="results-summary" style={{ marginBottom: 16 }}>
            <strong>Source QA</strong>
            <span> | accepted: {qaCounts.accepted || 0}</span>
            <span> | warning: {qaCounts.warning || 0}</span>
            <span> | needs review: {qaCounts.needs_review || 0}</span>
            <span> | rejected: {qaCounts.rejected || 0}</span>
            <span> | ready for synthesis: {readySourceCount}</span>
            <button className="btn-sm" onClick={handleRunSourceQc} disabled={!!loading} style={{ marginLeft: 8 }}>
              {loading === "source-qc" ? "Running source QA..." : "Run Source QA"}
            </button>
          </div>
          {blockedQuestionIds.length > 0 && (
            <p className="hint" style={{ color: "#b45309" }}>
              Synthesis is blocked for questions {blockedQuestionIds.join(", ")} until at least one source is accepted/warning or the question is excluded.
            </p>
          )}

          {/* Synthesis comments */}
          <div className="synthesis-options">
            <textarea
              className="synthesis-comments"
              placeholder="Additional instructions for synthesis (optional)..."
              value={synthesisComments}
              onChange={(e) => setSynthesisComments(e.target.value)}
              rows={3}
            />
            {excludedQuestions.size > 0 && (
              <p className="hint">
                {excludedQuestions.size} question(s) excluded from synthesis.
              </p>
            )}
          </div>

          <div className="btn-row">
            <button className="btn-primary" onClick={handleSynthesize} disabled={!!loading || blockedQuestionIds.length > 0 || readySourceCount === 0}>
              {loading === "synthesize"
                ? "Generating draft..."
                : report ? "Re-generate draft" : "Generate Draft"}
            </button>
            {report && !isSynthesizing && (
              <>
                <button onClick={handleRunReportQc} disabled={!!loading}>
                  {loading === "report-qc" ? "Running QC..." : "Run Report QC"}
                </button>
                <button onClick={handleScore} disabled={!!loading || latestReportQcStatus === "failed"}>
                  {loading === "score" ? "Scoring..." : "Score Completeness"}
                </button>
                <button className="btn" onClick={() => handleExport("pdf")} disabled={!!loading}>
                  {exportDraft ? "Export Draft PDF" : "Export PDF"}
                </button>
                <button className="btn" onClick={() => handleExport("docx")} disabled={!!loading}>
                  {exportDraft ? "Export Draft DOCX" : "Export DOCX"}
                </button>
                <button className="btn" onClick={() => handleExport("md")} disabled={!!loading}>
                  {exportDraft ? "Export Draft MD" : "Export MD"}
                </button>
                {report.supplement_content && (
                  <>
                    <button className="btn" onClick={() => handleExport("supplement-pdf")} disabled={!!loading}>
                      Export Supplement PDF
                    </button>
                    <button className="btn" onClick={() => handleExport("supplement-docx")} disabled={!!loading}>
                      Export Supplement DOCX
                    </button>
                    <button className="btn" onClick={() => handleExport("supplement-md")} disabled={!!loading}>
                      Export Supplement MD
                    </button>
                  </>
                )}
              </>
            )}
          </div>
          {report && latestReportQc && (
            <div className="score-card">
              <h3>Report QC: {formatStatus(latestReportQc.status)}</h3>
              {latestReportQcMetrics && (
                <p className="hint">
                  Sections: {String(latestReportQcMetrics.top_level_section_count || 0)}
                  {" | "}
                  Citations: {String(latestReportQcMetrics.inline_citation_count || 0)}
                  {" | "}
                  Bibliography: {String(latestReportQcMetrics.bibliography_count || 0)}
                </p>
              )}
              {blockingChecks.length > 0 ? (
                <div className="gaps">
                  <h4>Blocking checks</h4>
                  <ul>
                    {blockingChecks.map((check, index) => (
                      <li key={index}>{String(check.message || check.check_type || "QC failure")}</li>
                    ))}
                  </ul>
                </div>
              ) : latestReportQcChecks.length > 0 ? (
                <div className="gaps">
                  <h4>Warnings</h4>
                  <ul>
                    {latestReportQcChecks
                      .filter((check) => check.status === "warning")
                      .slice(0, 6)
                      .map((check, index) => (
                        <li key={index}>{String(check.message || check.check_type || "QC warning")}</li>
                      ))}
                  </ul>
                </div>
              ) : (
                <p className="hint">No blocking QC issues detected.</p>
              )}
              {exportDraft && (
                <p className="hint" style={{ color: "#b45309" }}>
                  Export is limited to marked draft files until report QC passes.
                </p>
              )}
            </div>
          )}

          {/* Critique panel — shown after draft generation */}
          {showCritique && critique && (
            <div className="critique-panel">
              <h3>Self-Critique</h3>
              <p className="hint">
                Review the critique below. Edit or add your own notes, then click "Revise Report" to generate an improved version.
              </p>
              <textarea
                className="critique-textarea"
                value={critique}
                onChange={(e) => setCritique(e.target.value)}
                rows={12}
              />
              <div className="btn-row">
                <button
                  className="btn-primary"
                  onClick={handleRevise}
                  disabled={!!loading || !critique.trim()}
                >
                  {loading === "revise" ? "Revising report..." : "Revise Report"}
                </button>
                <button onClick={() => setShowCritique(false)}>
                  Dismiss critique
                </button>
              </div>
            </div>
          )}

          {/* Report version library */}
          {reportList.length > 1 && (
            <div className="report-library">
              <h3>Report Versions</h3>
              <div className="version-list">
                {reportList.map((r) => (
                  <button
                    key={r.version}
                    className={`version-btn ${selectedVersion === r.version ? "version-active" : ""}`}
                    onClick={() => handleSelectVersion(r.version)}
                  >
                    <span>v{r.version}</span>
                    <span className="version-meta">
                      {r.word_count} words
                      {r.score != null && ` | ${r.score}/100`}
                      {r.latest_qc_status && ` | QC ${r.latest_qc_status}`}
                    </span>
                    {r.created_at && (
                      <span className="version-date">
                        {new Date(r.created_at).toLocaleString()}
                      </span>
                    )}
                  </button>
                ))}
              </div>
            </div>
          )}

          {scoreData && (
            <div className="score-card">
              <h3>Completeness Score: {scoreData.overall_score as number}/100</h3>
              {scoreDimensions && (
                <div className="dimensions">
                  {Object.entries(scoreDimensions).map(
                    ([key, val]) => (
                      <div key={key} className="dimension">
                        <span>{key}</span>
                        <div className="bar">
                          <div className="bar-fill" style={{ width: `${val}%` }} />
                        </div>
                        <span>{val}</span>
                      </div>
                    )
                  )}
                </div>
              )}
              {scoreGaps && (
                <div className="gaps">
                  <h4>Gaps:</h4>
                  <ul>
                    {scoreGaps.map((g, i) => (
                      <li key={i}>{g}</li>
                    ))}
                  </ul>
                  <button className="btn-primary" onClick={handleRefine} disabled={!!loading || latestReportQcStatus === "failed"}>
                    {loading === "refine" ? "Generating..." : "Generate Refinement Questions"}
                  </button>
                </div>
              )}
            </div>
          )}

          {report && (
            <div className={`report-content ${isSynthesizing ? "report-stale" : ""}`}>
              {isSynthesizing && (
                <div className="generating-banner">
                  {loading === "synthesize" ? "Generating new draft..." : "Revising report..."} — showing previous version (v{report.version})
                </div>
              )}
              <div className="report-meta">
                Version {report.version} | Word count: {report.word_count} | Est. pages: {Math.round(report.word_count / 400)}
              </div>
              <div className="markdown-content">
                <SafeMarkdown>{report.content}</SafeMarkdown>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
