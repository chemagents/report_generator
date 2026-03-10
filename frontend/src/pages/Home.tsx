import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { listProjects, createProject, deleteProject } from "../api";

interface Project {
  id: number;
  title: string;
  theme_question: string;
  status: string;
}

export default function Home() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [title, setTitle] = useState("");
  const [theme, setTheme] = useState("");
  const [creating, setCreating] = useState(false);
  const nav = useNavigate();

  const load = () => listProjects().then(setProjects);
  useEffect(() => { load(); }, []);

  const handleCreate = async () => {
    if (!title.trim() || !theme.trim()) return;
    setCreating(true);
    try {
      const p = await createProject(title.trim(), theme.trim());
      nav(`/project/${p.id}`);
    } finally {
      setCreating(false);
    }
  };

  const handleDelete = async (id: number) => {
    if (!confirm("Delete this project?")) return;
    await deleteProject(id);
    load();
  };

  return (
    <div className="page">
      <h1>Report Generator</h1>
      <p>Generate 40-50 page scientific reports using deep research synthesis.</p>

      <div className="card">
        <h2>New Project</h2>
        <input
          placeholder="Project title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
        />
        <textarea
          placeholder="Medical/scientific theme or question..."
          value={theme}
          onChange={(e) => setTheme(e.target.value)}
          rows={3}
        />
        <button onClick={handleCreate} disabled={creating}>
          {creating ? "Creating..." : "Create Project"}
        </button>
      </div>

      {projects.length > 0 && (
        <div className="card">
          <h2>Projects</h2>
          <div className="project-list">
            {projects.map((p) => (
              <div key={p.id} className="project-item">
                <div className="project-info" onClick={() => nav(`/project/${p.id}`)}>
                  <strong>{p.title}</strong>
                  <span className={`status status-${p.status}`}>{p.status}</span>
                  <small>{p.theme_question.slice(0, 100)}...</small>
                </div>
                <button className="btn-sm btn-danger" onClick={() => handleDelete(p.id)}>
                  Delete
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
