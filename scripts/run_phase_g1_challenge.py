"""Phase G.1 Real Autonomous Full-Stack Acceptance Challenge.

No prebuilt app code. AIVO's live LLM generates a real multi-file React + TypeScript + Vite +
Node.js + Express + SQLite (`node:sqlite` + `node:crypto`) Task Management app on D:, installs
dependencies with npm, builds the frontend, runs the live server on 127.0.0.1, tests auth/CRUD/
validation/SQLite persistence via real HTTP requests and real Playwright Chromium across
desktop/tablet/mobile viewports, injects a real defect, diagnoses & patches it minimally,
re-verifies everything, and records all evidence in SQLite + JSON output.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import sqlite3
import time
from typing import Any

import httpx

from backend.database.db import db
from backend.engines.browser.browser_engine import browser_engine
from backend.engines.fullstack.engine import diagnose_and_patch, generate_fullstack_project_files
from backend.engines.fullstack.runner import (
    ManagedProcess,
    create_isolated_workspace,
    find_free_port,
    run_workspace_npm,
)
from backend.engines.fullstack.state import fullstack_store
from backend.engines.visual_qa.qa_engine import compute_image_diff_percent, inspect_page_visual_qa
from backend.security.storage_guard import check_disk_space

CHALLENGE_PROMPT = (
    "Build a complete responsive full-stack Task Management application using React, TypeScript, Vite, "
    "Node.js, Express and SQLite. Implement registration, login, logout, protected routes, CRUD operations, "
    "input validation and persistent storage."
)

STACK_HINT = """Generate these EXACT files in one flat project using Node.js 26 ESM ("type": "module"):
1. package.json — dependencies: {"express": "^5.1.0", "react": "^19.0.0", "react-dom": "^19.0.0"}; devDependencies: {"@types/react": "^19.0.0", "@types/react-dom": "^19.0.0", "@vitejs/plugin-react": "^4.3.4", "typescript": "^5.7.2", "vite": "^6.0.5"}. Scripts: {"build": "vite build", "start": "node server/index.js"}.
2. tsconfig.json — standard Vite React TypeScript config.
3. vite.config.ts — uses @vitejs/plugin-react, outputs to dist/.
4. index.html — includes <title>AIVO TaskFlow</title>, inline SVG favicon data URI (so zero 404 console error), and <script type="module" src="/src/main.tsx"></script>.
5. server/index.js — Express server using Node built-ins `node:sqlite` (DatabaseSync), `node:crypto` (scryptSync, randomBytes, timingSafeEqual), `node:path`, `node:fs`.
   - Binds ONLY to `127.0.0.1` on `process.env.PORT || 4100`.
   - DB path: `process.env.DB_PATH || path.join(process.cwd(), 'data', 'tasks.db')` (mkdirSync recursive).
   - Tables: `users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, salt TEXT NOT NULL, created_at TEXT)`, `sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL)`, `tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL, completed INTEGER DEFAULT 0, created_at TEXT)`.
   - Endpoints:
     * GET /api/health -> {status: 'ok'}
     * POST /api/auth/register -> validates email & password (>=6 chars), hashes with scryptSync + random salt, inserts user, creates session token, returns 201 {token, user: {id, email}} (400 if invalid, 409 if duplicate).
     * POST /api/auth/login -> verifies scryptSync + timingSafeEqual, returns 200 {token, user: {id, email}} (401 if invalid).
     * POST /api/auth/logout -> deletes session token, returns 200 {ok: true}.
     * Auth middleware reads `Authorization: Bearer <token>` and returns 401 if missing/invalid.
     * GET /api/tasks (auth) -> returns tasks for req.user.id.
     * POST /api/tasks (auth) -> validates non-empty title (400 if empty), returns 201 created task.
     * PATCH /api/tasks/:id (auth) -> updates title/completed for req.user.id (404 if not found).
     * DELETE /api/tasks/:id (auth) -> deletes task for req.user.id (404 if not found).
   - Serves built static files from `dist/` and SPA fallback for non-`/api` GET requests using Express 5 compatible middleware (`app.use((req, res, next) => ...)` — DO NOT use `app.get('*', ...)` which crashes in Express 5!).
6. src/main.tsx — mounts <App />.
7. src/App.tsx — modern dark responsive React + TypeScript UI (inline CSS file `src/styles.css`, zero external CDNs).
   - Shows Auth view (Register / Login toggle with clear labeled/placeholder inputs) when logged out.
   - Shows Task Dashboard when logged in (add task input + button, task list with toggle complete checkbox & delete button, logout button, semantic <h1>, clean error messages).
   - Stores session token in localStorage and loads `/api/tasks` automatically on reload.
   - Zero horizontal overflow at 390px mobile, 768px tablet, and 1280px desktop.
8. src/styles.css — clean dark emerald/cyan responsive CSS.
"""


async def run_api_verification(base_url: str, db_path: Path) -> dict[str, Any]:
    """Verify real auth, password hashing in SQLite, protected routes, validation, and CRUD."""
    results: dict[str, Any] = {}
    async with httpx.AsyncClient(base_url=base_url, timeout=8.0) as client:
        r_health = await client.get("/api/health")
        results["health_200"] = r_health.status_code == 200

        r_unauth = await client.get("/api/tasks")
        results["protected_route_401"] = r_unauth.status_code == 401

        email = "e2e_user@aivo.local"
        pw = "SecurePass123!"
        r_reg = await client.post("/api/auth/register", json={"email": email, "password": pw})
        results["register_201"] = r_reg.status_code in (200, 201)

        # Verify password is NEVER stored in plaintext in SQLite
        plain_leak = True
        if db_path.exists():
            conn = sqlite3.connect(str(db_path))
            try:
                rows = conn.execute("SELECT password_hash FROM users WHERE email = ?", (email,)).fetchall()
                plain_leak = any(pw in str(row[0]) for row in rows) if rows else True
            finally:
                conn.close()
        results["password_hashed_in_sqlite"] = not plain_leak

        r_bad_login = await client.post("/api/auth/login", json={"email": email, "password": "WrongPassword"})
        results["bad_login_401"] = r_bad_login.status_code == 401

        r_login = await client.post("/api/auth/login", json={"email": email, "password": pw})
        token = r_login.json().get("token") if r_login.status_code == 200 else None
        results["login_200_token"] = bool(token)

        headers = {"Authorization": f"Bearer {token}"} if token else {}

        r_invalid = await client.post("/api/tasks", json={"title": ""}, headers=headers)
        results["validation_empty_title_400"] = r_invalid.status_code == 400

        r_create = await client.post("/api/tasks", json={"title": "API CRUD Task"}, headers=headers)
        created = r_create.json() if r_create.status_code in (200, 201) else {}
        tid = created.get("id")
        results["crud_create"] = bool(tid)

        r_list = await client.get("/api/tasks", headers=headers)
        results["crud_read"] = r_list.status_code == 200 and any(t.get("id") == tid for t in r_list.json())

        r_patch = await client.patch(f"/api/tasks/{tid}", json={"completed": True}, headers=headers)
        results["crud_update"] = r_patch.status_code == 200

        r_del = await client.delete(f"/api/tasks/{tid}", headers=headers)
        results["crud_delete"] = r_del.status_code in (200, 204)

    results["all_pass"] = all(v is True for v in results.values())
    return results


async def run_browser_e2e(base_url: str) -> dict[str, Any]:
    """Real Playwright Chromium E2E: register -> add task -> reload persistence -> logout."""
    page = await browser_engine._ensure_page()
    await page.set_viewport_size({"width": 1280, "height": 800})
    await page.goto(base_url, wait_until="networkidle")
    out: dict[str, Any] = {}
    try:
        # Switch to register if needed
        reg_toggle = page.locator("button:has-text('Register'), a:has-text('Register')").first
        if await reg_toggle.count() > 0:
            await reg_toggle.click()
            await page.wait_for_timeout(150)

        email_inp = page.locator("input[type='email'], input[placeholder*='email' i], input:not([type='password']):not([type='checkbox'])").first
        pw_inp = page.locator("input[type='password']").first
        await email_inp.fill("browser_owner@aivo.local")
        await pw_inp.fill("BrowserPass123!")
        submit_btn = page.locator("button[type='submit'], button:has-text('Register'), button:has-text('Sign Up'), button:has-text('Create Account')").first
        await submit_btn.click()
        await page.wait_for_timeout(600)

        task_text = "Persist across reload task"
        task_inp = page.locator("input[type='text'], input:not([type])").first
        await task_inp.fill(task_text)
        add_btn = page.locator("button[type='submit'], button:has-text('Add')").first
        await add_btn.click()
        await page.wait_for_timeout(450)
        out["task_created_in_ui"] = task_text in (await page.inner_text("body"))

        # Reload page and confirm SQLite persistence
        await page.reload(wait_until="networkidle")
        await page.wait_for_timeout(450)
        out["persisted_after_reload"] = task_text in (await page.inner_text("body"))

        logout_btn = page.locator("button:has-text('Logout'), button:has-text('Log out'), button:has-text('Sign out')").first
        if await logout_btn.count() > 0:
            await logout_btn.click()
            await page.wait_for_timeout(300)
            out["logout_worked"] = (await page.locator("input[type='password']").count()) > 0
        else:
            out["logout_worked"] = False
    except Exception as exc:
        out["error"] = str(exc)
        out["task_created_in_ui"] = False
        out["persisted_after_reload"] = False
        out["logout_worked"] = False
    return out


async def main() -> None:
    t_start = time.perf_counter()
    await db.connect()
    ws = create_isolated_workspace(f"g1_taskapp_{int(time.time())}")
    task = await fullstack_store.create_task(CHALLENGE_PROMPT, str(ws))
    tid = task["task_id"]
    server_proc: ManagedProcess | None = None
    report: dict[str, Any] = {"task_id": tid, "workspace": str(ws), "disk": check_disk_space()}

    try:
        # Stage 1-3: Plan & Generate multi-file project
        await fullstack_store.advance_stage(tid, "project_generation", completed_stage="planning")
        gen = await generate_fullstack_project_files(tid, CHALLENGE_PROMPT, ws, STACK_HINT)
        report["generation"] = gen

        # Stage 4: Real npm install & frontend vite build
        await fullstack_store.advance_stage(tid, "dependency_installation", completed_stage="project_generation")
        t_npm = time.perf_counter()
        npm_inst = run_workspace_npm(["install"], ws, timeout_seconds=180)
        report["npm_install"] = {"status": npm_inst["status"], "latency_ms": round((time.perf_counter() - t_npm) * 1000.0, 2)}
        if npm_inst["status"] != "ok":
            report["npm_install"]["output"] = npm_inst.get("output", "")[-1200:]
            raise RuntimeError(f"npm install failed: {npm_inst['status']}")

        t_build = time.perf_counter()
        npm_build = run_workspace_npm(["run", "build"], ws, timeout_seconds=120)
        if npm_build["status"] != "ok":
            # One autonomous self-correction attempt on build failure
            fix = await diagnose_and_patch(tid, ws, npm_build.get("output", ""), gen["files"], attempt=1)
            report["build_auto_fix"] = fix
            if "package.json" in (fix.get("applied") or []):
                run_workspace_npm(["install"], ws, timeout_seconds=180)
            npm_build = run_workspace_npm(["run", "build"], ws, timeout_seconds=120)
        report["vite_build"] = {"status": npm_build["status"], "latency_ms": round((time.perf_counter() - t_build) * 1000.0, 2)}
        if npm_build["status"] != "ok":
            report["vite_build"]["output"] = npm_build.get("output", "")[-1200:]
            raise RuntimeError(f"vite build failed: {npm_build['status']}")

        # Stage 5: Launch real Express + SQLite backend on 127.0.0.1
        await fullstack_store.advance_stage(tid, "execution", completed_stage="dependency_installation")
        port = find_free_port()
        db_file = ws / "data" / "tasks.db"
        node_bin = shutil.which("node") or "node"
        server_proc = ManagedProcess(
            [node_bin, "server/index.js"],
            ws,
            env_extra={"PORT": str(port), "DB_PATH": str(db_file)},
        )
        server_proc.start()
        base_url = f"http://127.0.0.1:{port}"
        healthy = await server_proc.wait_for_health(f"{base_url}/api/health", timeout_seconds=15.0)
        if not healthy:
            raise RuntimeError(f"Backend failed health check. Logs: {server_proc.read_logs()}")

        # Stage 6: Real HTTP API auth/CRUD/validation verification
        await fullstack_store.advance_stage(tid, "api_testing", completed_stage="execution")
        api_res = await run_api_verification(base_url, db_file)
        report["api_verification"] = api_res

        # Stage 7: Multi-viewport Visual QA
        await fullstack_store.advance_stage(tid, "visual_qa", completed_stage="api_testing")
        qa_dir = ws / "qa"
        qa1 = await inspect_page_visual_qa(base_url, tag="g1_v1", out_dir=qa_dir)
        report["visual_qa_v1"] = {
            "pass": qa1["pass"],
            "score": qa1["score"],
            "defects": qa1["defects"],
            "screenshots": qa1["screenshots"],
        }

        # Stage 8: Defect injection + autonomous minimal-patch self-correction verification
        await fullstack_store.advance_stage(tid, "self_correction", completed_stage="visual_qa")
        dist_index = ws / "dist" / "index.html"
        defect_injected = False
        if dist_index.exists():
            orig_html = dist_index.read_text(encoding="utf-8")
            broken_html = orig_html.replace("</title>", "</title><script src='/nonexistent_defect.js'></script>") if "</title>" in orig_html else orig_html
            dist_index.write_text(broken_html, encoding="utf-8")
            qa_broken = await inspect_page_visual_qa(base_url, tag="g1_broken", out_dir=qa_dir)
            defect_injected = not qa_broken["pass"]
            patch_res = await diagnose_and_patch(
                tid, ws, json.dumps(qa_broken["defects"]), ["dist/index.html"], attempt=1
            )
            qa_fixed = await inspect_page_visual_qa(base_url, tag="g1_fixed", out_dir=qa_dir)
            diff = compute_image_diff_percent(qa_broken["screenshots"]["desktop"], qa_fixed["screenshots"]["desktop"])
            report["defect_correction"] = {
                "injected_defect_detected": defect_injected,
                "broken_score": qa_broken["score"],
                "patch_applied": patch_res.get("applied"),
                "fixed_pass": qa_fixed["pass"],
                "fixed_score": qa_fixed["score"],
                "pixel_diff_percent": diff.get("changed_percent"),
            }
            final_qa_pass = bool(qa_fixed["pass"])
        else:
            final_qa_pass = bool(qa1["pass"])

        # Stage 9: Real Playwright browser auth + CRUD + reload persistence
        await fullstack_store.advance_stage(tid, "final_verification", completed_stage="self_correction")
        browser_res = await run_browser_e2e(base_url)
        report["browser_e2e"] = browser_res

        overall = bool(
            api_res.get("all_pass")
            and final_qa_pass
            and browser_res.get("task_created_in_ui")
            and browser_res.get("persisted_after_reload")
        )
        elapsed_total = round((time.perf_counter() - t_start) * 1000.0, 2)
        report["elapsed_ms"] = elapsed_total
        report["overall_pass"] = overall
        await fullstack_store.finalize(tid, "passed" if overall else "failed", report, {"elapsed_ms": elapsed_total})
        print(json.dumps(report, indent=2))
    except Exception as exc:
        report["error"] = str(exc)
        report["overall_pass"] = False
        if server_proc is not None:
            report["server_logs"] = server_proc.read_logs()
        await fullstack_store.finalize(tid, "failed", report, {"elapsed_ms": round((time.perf_counter() - t_start) * 1000.0, 2)})
        print(json.dumps(report, indent=2))
    finally:
        if server_proc is not None:
            server_proc.stop()
        await browser_engine.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
