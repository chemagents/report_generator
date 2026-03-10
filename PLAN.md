# Report Generator - Implementation Plan

## Overview
Web app to generate 40-50 page scientific reports (patent & market research, medical themes) by orchestrating multiple deep research sessions from ChatGPT/Claude/Gemini.

## Architecture
- **Backend:** FastAPI (Python)
- **Frontend:** React (Vite + TypeScript)
- **Database:** SQLite via SQLAlchemy
- **Scraping:** Playwright (headless browser for JS-rendered pages)
- **LLM:** OpenRouter API with model selector (cheap models for dev)
- **Export:** Markdown internally → PDF via weasyprint

## Project Structure

```
report_generator/
├── backend/
│   ├── main.py                 # FastAPI app entry point
│   ├── requirements.txt
│   ├── config.py               # Settings, env vars
│   ├── database.py             # SQLAlchemy setup, models
│   ├── routers/
│   │   ├── projects.py         # CRUD for research projects
│   │   ├── research.py         # Questions, deep research results
│   │   └── reports.py          # Report generation, export
│   ├── services/
│   │   ├── llm.py              # OpenRouter API client
│   │   ├── scraper.py          # Playwright scraper for shared convos
│   │   ├── synthesizer.py      # Merge research into report
│   │   ├── scorer.py           # Completeness scoring
│   │   └── exporter.py         # Markdown → PDF
│   └── data/                   # SQLite DB file, uploads
├── frontend/
│   ├── package.json
│   ├── src/
│   │   ├── App.tsx
│   │   ├── api.ts              # Backend API client
│   │   ├── pages/
│   │   │   ├── Home.tsx        # Project list
│   │   │   ├── Project.tsx     # Main project workflow page
│   │   │   └── Report.tsx      # Report viewer/export
│   │   └── components/
│   │       ├── OutlineView.tsx
│   │       ├── QuestionList.tsx
│   │       ├── ResearchInput.tsx   # URL input + file upload
│   │       ├── ReportViewer.tsx    # Markdown rendered view
│   │       ├── ScoreCard.tsx       # Completeness score display
│   │       └── ModelSelector.tsx
│   └── index.html
└── .env                        # OPENROUTER_API_KEY
```

## Database Schema

**projects**
- id, title, theme_question, created_at, updated_at, status (draft/researching/synthesizing/complete)

**outlines**
- id, project_id, content (markdown), version, created_at

**research_questions**
- id, project_id, round (1, 2, ...), question_text, status (pending/answered), created_at

**research_results**
- id, question_id, source_type (scraped_url/uploaded_md), source_url, content (markdown), created_at

**reports**
- id, project_id, content (markdown), score, score_details (JSON), version, created_at

## API Endpoints

```
POST   /api/projects                    # Create project with theme
GET    /api/projects                    # List projects
GET    /api/projects/{id}               # Get project details

POST   /api/projects/{id}/outline       # Generate outline via LLM
GET    /api/projects/{id}/outline       # Get current outline

POST   /api/projects/{id}/questions     # Generate research questions from outline
GET    /api/projects/{id}/questions     # Get all questions

POST   /api/research/scrape             # Scrape a shared conversation URL
POST   /api/research/upload             # Upload .md file for a question
GET    /api/research/{question_id}      # Get research result

POST   /api/projects/{id}/synthesize    # Synthesize all results into report
GET    /api/projects/{id}/report        # Get current report
POST   /api/projects/{id}/score         # Score report completeness
POST   /api/projects/{id}/refine        # Generate additional questions if gaps found

GET    /api/projects/{id}/export/pdf    # Export report as PDF
GET    /api/projects/{id}/export/md     # Export report as Markdown

GET    /api/models                      # List available OpenRouter models
PUT    /api/settings                    # Update API key, selected model
```

## User Workflow (UI)

1. **Home page:** List of projects, "New Project" button
2. **New project:** Enter medical theme → generates outline → shows outline
3. **Research phase:** Shows 6-9 questions with copy buttons. For each question:
   - Paste a shared conversation URL → app scrapes it
   - OR upload a .md file
   - Status indicator per question (pending/done)
4. **Synthesis:** "Generate Report" button → shows report in markdown viewer
5. **Scoring:** Automatic completeness score (pages, section coverage, source count)
6. **Refinement:** If score < threshold, shows additional questions → repeat step 3
7. **Export:** Download as PDF or Markdown

## Implementation Order (Phases)

### Phase 1: Backend skeleton + LLM integration
- FastAPI app, config, database models
- OpenRouter LLM client with model listing/selection
- Outline generation endpoint
- Question generation endpoint

### Phase 2: Research input (scraping + upload)
- Playwright scraper for ChatGPT shared conversations
- .md file upload endpoint
- Store research results in DB

### Phase 3: Report synthesis + scoring
- Synthesizer service: merge all research into structured report
- Completeness scorer (page count, section coverage, source density)
- Refinement question generation

### Phase 4: Frontend
- React app with routing
- Project creation flow
- Research input UI (URL + file upload)
- Report viewer with markdown rendering
- PDF export

### Phase 5: Polish
- Claude/Gemini scraping support
- Better PDF formatting
- Error handling, loading states
- Settings page (API key, model)
