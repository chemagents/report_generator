#!/bin/bash
# Start both backend and frontend dev servers

cd "$(dirname "$0")"

echo "Starting backend..."
(cd backend && ../venv/bin/uvicorn main:app --reload --host 10.0.5.55 --port 8000) &
BACKEND_PID=$!

echo "Starting frontend..."
(cd frontend && npm run dev -- --host 10.0.5.55) &
FRONTEND_PID=$!

echo ""
echo "Backend:  http://10.0.5.55:8000"
echo "Frontend: http://10.0.5.55:5173"
echo "API docs: http://10.0.5.55:8000/docs"
echo ""
echo "Press Ctrl+C to stop both servers"

trap "kill $BACKEND_PID $FRONTEND_PID 2>/dev/null; exit" SIGINT SIGTERM
wait
