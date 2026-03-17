const BASE =
  import.meta.env.VITE_API_BASE_URL ||
  `${window.location.protocol}//${window.location.hostname}:8000/api`;

async function request(path: string, options?: RequestInit) {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...options?.headers,
      },
    });
  } catch (e) {
    throw new Error(`Сервер недоступен (${path}): ${e instanceof Error ? e.message : e}`);
  }
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    const detail = err?.detail || res.statusText;
    throw new Error(`[${res.status}] ${detail}`);
  }
  return res;
}

export async function listProjects() {
  return (await request("/projects")).json();
}

export async function createProject(title: string, theme_question: string) {
  return (
    await request("/projects", {
      method: "POST",
      body: JSON.stringify({ title, theme_question }),
    })
  ).json();
}

export async function getProject(id: number) {
  return (await request(`/projects/${id}`)).json();
}

export async function deleteProject(id: number) {
  return (await request(`/projects/${id}`, { method: "DELETE" })).json();
}

export async function generateOutline(projectId: number, model?: string) {
  return (
    await request(`/projects/${projectId}/outline`, {
      method: "POST",
      body: JSON.stringify({ model }),
    })
  ).json();
}

export async function generateQuestions(projectId: number, model?: string, count?: number) {
  return (
    await request(`/projects/${projectId}/questions`, {
      method: "POST",
      body: JSON.stringify({ model, count }),
    })
  ).json();
}

export async function scrapeResearch(questionId: number, url: string) {
  return (
    await request("/research/scrape", {
      method: "POST",
      body: JSON.stringify({ question_id: questionId, url }),
    })
  ).json();
}

export async function saveDraftUrl(questionId: number, url: string) {
  return (
    await request(`/questions/${questionId}/draft-url`, {
      method: "PATCH",
      body: JSON.stringify({ draft_url: url }),
    })
  ).json();
}

export async function pasteResearch(questionId: number, content: string, sourceLabel?: string) {
  return (
    await request("/research/paste", {
      method: "POST",
      body: JSON.stringify({ question_id: questionId, content, source_label: sourceLabel || "pasted text" }),
    })
  ).json();
}

export async function uploadResearch(questionId: number, file: File) {
  const form = new FormData();
  form.append("question_id", String(questionId));
  form.append("file", file);
  const res = await fetch(`${BASE}/research/upload`, {
    method: "POST",
    body: form,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || res.statusText);
  }
  return res.json();
}

export async function retryResearchArchive(resultId: number) {
  return (
    await request(`/research/${resultId}/retry-archive`, {
      method: "POST",
    })
  ).json();
}

export async function reviewResearchResult(
  resultId: number,
  sourceQualityStatus: string,
  topicRelevanceStatus?: string,
  note?: string,
) {
  return (
    await request(`/research/${resultId}/review`, {
      method: "PATCH",
      body: JSON.stringify({
        source_quality_status: sourceQualityStatus,
        topic_relevance_status: topicRelevanceStatus,
        note: note || "",
      }),
    })
  ).json();
}

export async function runProjectSourceQc(projectId: number) {
  return (
    await request(`/projects/${projectId}/source-qc`, {
      method: "POST",
    })
  ).json();
}

export async function synthesizeReport(
  projectId: number,
  model?: string,
  comments?: string,
  excludedQuestionIds?: number[],
) {
  return (
    await request(`/projects/${projectId}/synthesize`, {
      method: "POST",
      body: JSON.stringify({
        model,
        comments: comments || "",
        excluded_question_ids: excludedQuestionIds || [],
      }),
    })
  ).json();
}

export async function reviseReport(
  projectId: number,
  critique: string,
  model?: string,
  comments?: string,
) {
  return (
    await request(`/projects/${projectId}/revise`, {
      method: "POST",
      body: JSON.stringify({
        critique,
        model,
        comments: comments || "",
      }),
    })
  ).json();
}

export async function listReports(projectId: number) {
  return (await request(`/projects/${projectId}/reports`)).json();
}

export async function getReport(projectId: number, version?: number) {
  const qs = version != null ? `?version=${version}` : "";
  return (await request(`/projects/${projectId}/report${qs}`)).json();
}

export async function scoreReport(projectId: number, model?: string) {
  return (
    await request(`/projects/${projectId}/score`, {
      method: "POST",
      body: JSON.stringify({ model }),
    })
  ).json();
}

export async function refineReport(projectId: number, model?: string) {
  return (
    await request(`/projects/${projectId}/refine`, {
      method: "POST",
      body: JSON.stringify({ model }),
    })
  ).json();
}

export async function runReportQc(projectId: number, version?: number) {
  return (
    await request(`/projects/${projectId}/qc`, {
      method: "POST",
      body: JSON.stringify({ version }),
    })
  ).json();
}

export async function getReportDebugSources(projectId: number, version?: number) {
  const qs = version != null ? `?version=${version}` : "";
  return (await request(`/projects/${projectId}/debug/sources${qs}`)).json();
}

export async function getReportQcFailures(projectId: number) {
  return (await request(`/projects/${projectId}/debug/qc-failures`)).json();
}

export async function listModels() {
  return (await request("/models")).json();
}

export function exportPdfUrl(projectId: number, version?: number, allowDraft?: boolean) {
  const params = new URLSearchParams();
  if (version != null) params.set("version", String(version));
  if (allowDraft) params.set("allow_draft", "1");
  const qs = params.toString() ? `?${params.toString()}` : "";
  return `${BASE}/projects/${projectId}/export/pdf${qs}`;
}

export function exportMdUrl(projectId: number, version?: number, allowDraft?: boolean) {
  const params = new URLSearchParams();
  if (version != null) params.set("version", String(version));
  if (allowDraft) params.set("allow_draft", "1");
  const qs = params.toString() ? `?${params.toString()}` : "";
  return `${BASE}/projects/${projectId}/export/md${qs}`;
}

export async function toggleQuestionExcluded(questionId: number, excluded: boolean) {
  return (
    await request(`/questions/${questionId}/excluded`, {
      method: "PATCH",
      body: JSON.stringify({ excluded }),
    })
  ).json();
}

export async function deleteQuestion(questionId: number) {
  return (
    await request(`/questions/${questionId}`, { method: "DELETE" })
  ).json();
}

export function exportDocxUrl(projectId: number, version?: number, allowDraft?: boolean) {
  const params = new URLSearchParams();
  if (version != null) params.set("version", String(version));
  if (allowDraft) params.set("allow_draft", "1");
  const qs = params.toString() ? `?${params.toString()}` : "";
  return `${BASE}/projects/${projectId}/export/docx${qs}`;
}

export function exportSupplementMdUrl(projectId: number, version?: number) {
  const qs = version != null ? `?version=${version}` : "";
  return `${BASE}/projects/${projectId}/export/supplement/md${qs}`;
}

export function exportSupplementPdfUrl(projectId: number, version?: number) {
  const qs = version != null ? `?version=${version}` : "";
  return `${BASE}/projects/${projectId}/export/supplement/pdf${qs}`;
}

export function exportSupplementDocxUrl(projectId: number, version?: number) {
  const qs = version != null ? `?version=${version}` : "";
  return `${BASE}/projects/${projectId}/export/supplement/docx${qs}`;
}
