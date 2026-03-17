#!/bin/bash
# Start both backend and frontend dev servers

cd "$(dirname "$0")"

HOST="${DEV_HOST:-localhost}"

echo "Starting backend..."
(cd backend && ../venv/bin/uvicorn main:app --reload --host "$HOST" --port 8000) &
BACKEND_PID=$!

echo "Starting frontend..."
(cd frontend && npm run dev -- --host "$HOST") &
FRONTEND_PID=$!

echo ""
echo "Backend:  http://$HOST:8000"
echo "Frontend: http://$HOST:5173"
echo "API docs: http://$HOST:8000/docs"
echo ""
echo "Press Ctrl+C to stop both servers"

trap "kill $BACKEND_PID $FRONTEND_PID 2>/dev/null; exit" SIGINT SIGTERM
wait
