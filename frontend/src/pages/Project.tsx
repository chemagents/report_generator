import { useEffect, useState, useCallback } from "react";
import { useParams } from "react-router-dom";
import ReactMarkdown from "react-markdown";
import rehypeRaw from "rehype-raw";
import ModelSelector from "../components/ModelSelector";
import * as api from "../api";

interface QuestionData {
  id: number;
  round: number;
  question_text: string;
  status: string;
  excluded: boolean;
  draft_url: string;
  results: { id: number; source_type: string; source_url: string }[];
}

interface ReportData {
  id: number;
  version: number;
  score: number | null;
  score_details: Record<string, unknown> | null;
}

interface ReportListItem {
  id: number;
  version: number;
  score: number | null;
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
  const [report, setReport] = useState<{ content: string; word_count: number; version: number } | null>(null);
  const [scoreData, setScoreData] = useState<Record<string, unknown> | null>(null);
  const [urls, setUrls] = useState<Record<number, string>>({});
  const [pasteTexts, setPasteTexts] = useState<Record<number, string>>({});
  const [showPaste, setShowPaste] = useState<Record<number, boolean>>({});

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

  useEffect(() => { load(); loadReportList(); }, [load, loadReportList]);

  const currentStep = (): Step => {
    if (!project) return "outline";
    if (!project.outline) return "outline";
    if (project.questions.length === 0) return "questions";
    const allAnswered = project.questions.every((q) => q.status === "answered");
    if (!allAnswered) return "research";
    return "report";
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
      await api.generateQuestions(projectId, model || undefined);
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
      setReport({ content: res.content, word_count: res.word_count, version: res.version });
      setSelectedVersion(res.version);
      if (res.critique) {
        setCritique(res.critique);
        setShowCritique(true);
      }
      await load();
      await loadReportList();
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
      setReport({ content: res.content, word_count: res.word_count, version: res.version });
      setSelectedVersion(res.version);
      setShowCritique(false);
      setCritique("");
      await load();
      await loadReportList();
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
      const res = await api.getReport(projectId, version);
      setReport({ content: res.content, word_count: res.word_count, version: res.version });
      if (res.critique) {
        setCritique(res.critique);
        setShowCritique(true);
      } else {
        setCritique("");
        setShowCritique(false);
      }
      if (res.score_details && !res.score_details.critique) setScoreData(res.score_details);
      else setScoreData(null);
    } catch {
      // ignore
    }
  };

  // Load latest report on mount
  useEffect(() => {
    api.getReport(projectId).then((res) => {
      setReport({ content: res.content, word_count: res.word_count, version: res.version });
      setSelectedVersion(res.version);
      if (res.critique) {
        setCritique(res.critique);
        setShowCritique(true);
      }
      if (res.score_details && !res.score_details.critique) setScoreData(res.score_details);
    }).catch(() => {});
  }, [projectId]);

  if (!project) return <div className="page">Loading...</div>;

  const step = currentStep();
  const answeredCount = project.questions.filter((q) => q.status === "answered").length;
  const rounds = [...new Set(project.questions.map((q) => q.round))].sort();
  const isSynthesizing = loading === "synthesize" || loading === "revise";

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
              <ReactMarkdown rehypePlugins={[rehypeRaw]}>{outline}</ReactMarkdown>
            </div>
            <div className="btn-row">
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

                    {q.status === "pending" && (
                      <div className="research-input">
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
                              {loading === `scrape-${q.id}` ? "Scraping..." : "Scrape"}
                            </button>
                          </div>
                          <div className="input-row">
                            <label className="file-upload">
                              Upload .md file
                              <input
                                type="file"
                                accept=".md,.txt,.markdown"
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
                    )}

                    {q.results && q.results.length > 0 && (
                      <div className="results-summary">
                        {q.results.map((r) => (
                          <span key={r.id} className="result-badge">
                            {r.source_type === "scraped_url" ? "Scraped" : r.source_type === "pasted_text" ? "Pasted" : `File: ${r.source_url}`}
                          </span>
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
            <button className="btn-primary" onClick={handleSynthesize} disabled={!!loading}>
              {loading === "synthesize"
                ? "Generating draft..."
                : report ? "Re-generate draft" : "Generate Draft"}
            </button>
            {report && !isSynthesizing && (
              <>
                <button onClick={handleScore} disabled={!!loading}>
                  {loading === "score" ? "Scoring..." : "Score Completeness"}
                </button>
                <a href={api.exportPdfUrl(projectId, selectedVersion ?? undefined)} className="btn">Export PDF</a>
                <a href={api.exportDocxUrl(projectId, selectedVersion ?? undefined)} className="btn">Export DOCX</a>
                <a href={api.exportMdUrl(projectId, selectedVersion ?? undefined)} className="btn">Export MD</a>
              </>
            )}
          </div>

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
              {scoreData.dimensions && (
                <div className="dimensions">
                  {Object.entries(scoreData.dimensions as Record<string, number>).map(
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
              {scoreData.gaps && (
                <div className="gaps">
                  <h4>Gaps:</h4>
                  <ul>
                    {(scoreData.gaps as string[]).map((g, i) => (
                      <li key={i}>{g}</li>
                    ))}
                  </ul>
                  <button className="btn-primary" onClick={handleRefine} disabled={!!loading}>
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
                <ReactMarkdown rehypePlugins={[rehypeRaw]}>{report.content}</ReactMarkdown>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
