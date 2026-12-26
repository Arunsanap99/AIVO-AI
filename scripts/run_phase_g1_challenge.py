"""Phase G.1 Real Autonomous Full-Stack Acceptance Challenge (Hardened).

- Enforces all 7 required files & real auth/CRUD/accessibility validation before build.
- Injects defect into ORIGINAL SOURCE (`index.html`), rebuilds, detects via Visual QA,
  patches SOURCE minimally via `diagnose_and_patch()`, rebuilds cleanly, and re-verifies.
- Tests SQLite password hashing, protected routes, validation, full CRUD, AND cross-user isolation.
- Tests real Playwright Chromium: register -> logout -> invalid login rejected -> valid login ->
  create task -> toggle/update task -> reload persistence -> delete task -> logout.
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

STACK_HINT = """Generate ALL 8 files in one flat project using Node.js 26 ESM ("type": "module"):
1. package.json — dependencies: {"express": "^5.1.0", "react": "^19.0.0", "react-dom": "^19.0.0"}; devDependencies: {"@types/react": "^19.0.0", "@types/react-dom": "^19.0.0", "@vitejs/plugin-react": "^4.3.4", "typescript": "^5.7.2", "vite": "^6.0.5"}. Scripts: {"build": "vite build", "start": "node server/index.js"}.
2. tsconfig.json — standard Vite React TypeScript config.
3. vite.config.ts — uses @vitejs/plugin-react, outputs to dist/.
4. index.html — includes <title>AIVO TaskFlow</title>, inline SVG favicon data URI, and <script type="module" src="/src/main.tsx"></script>.
5. server/index.js — Express 5 server using Node built-ins `node:sqlite` (DatabaseSync), `node:crypto` (scryptSync, randomBytes, timingSafeEqual), `node:path`, `node:fs`.
   - Binds ONLY to `127.0.0.1` on `process.env.PORT || 4100`.
   - DB path: `process.env.DB_PATH || path.join(process.cwd(), 'data', 'tasks.db')` (mkdirSync recursive).
   - Tables: `users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, salt TEXT NOT NULL, created_at TEXT)`, `sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL)`, `tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, title TEXT NOT NULL, completed INTEGER DEFAULT 0, created_at TEXT)`.
   - Endpoints:
     * GET /api/health -> {status: 'ok'}
     * POST /api/auth/register -> validates email & password (>=6 chars), hashes with scryptSync + random salt, inserts user, creates session token, returns 201 {token, user: {id, email}} (400 invalid, 409 duplicate).
     * POST /api/auth/login -> verifies scryptSync + timingSafeEqual, returns 200 {token, user: {id, email}} (401 invalid).
     * POST /api/auth/logout -> deletes session token, returns 200 {ok: true}.
     * Auth middleware reads `Authorization: Bearer <token>` and returns 401 if missing/invalid.
     * GET /api/tasks (auth) -> ONLY tasks where user_id = req.user.id.
     * POST /api/tasks (auth) -> validates non-empty title (400 if empty), returns 201 created task.
     * PATCH /api/tasks/:id (auth) -> updates title/completed ONLY where id=? AND user_id=req.user.id (404 otherwise).
     * DELETE /api/tasks/:id (auth) -> deletes ONLY where id=? AND user_id=req.user.id (404 otherwise).
   - Serves built static files from `dist/` and SPA fallback using Express 5 middleware `app.use((req, res, next) => ...)` (DO NOT use `app.get('*', ...)`).
6. src/main.tsx — mounts <App /> and imports './styles.css'.
7. src/App.tsx — modern dark responsive React + TypeScript UI:
   - Logged out view: Auth card with Register / Login mode toggle, `<input type="email" aria-label="Email" placeholder="Email" />`, `<input type="password" aria-label="Password" placeholder="Password" />`, submit button, loading & error state messages.
   - Logged in view: Task dashboard with semantic `<h1>`, Logout button, `<input type="text" aria-label="New task" placeholder="Add a new task..." />`, Add button, task list with `<input type="checkbox" aria-label="Toggle complete" />`, Delete button, loading & error states.
   - Stores session token in localStorage and fetches `/api/tasks` on load/reload.
8. src/styles.css — clean dark emerald/cyan responsive CSS with zero horizontal overflow at 390px, 768px, and 1280px.
"""


async def run_api_verification(base_url: str, db_path: Path) -> dict[str, Any]:
    """Verify real auth, SQLite hashing, protected routes, validation, CRUD, and cross-user isolation."""
    results: dict[str, Any] = {}
    async with httpx.AsyncClient(base_url=base_url, timeout=8.0) as client:
        r_health = await client.get("/api/health")
        results["health_200"] = r_health.status_code == 200

        r_unauth = await client.get("/api/tasks")
        results["protected_route_401"] = r_unauth.status_code == 401

        email_a, pw_a = "user_a@aivo.local", "SecurePassA1!"
        r_reg_a = await client.post("/api/auth/register", json={"email": email_a, "password": pw_a})
        results["register_201"] = r_reg_a.status_code in (200, 201)

        # Verify password is NEVER stored in plaintext in SQLite
        plain_leak = True
        if db_path.exists():
            conn = sqlite3.connect(str(db_path))
            try:
                rows = conn.execute("SELECT password_hash FROM users WHERE email = ?", (email_a,)).fetchall()
                plain_leak = any(pw_a in str(row[0]) for row in rows) if rows else True
            finally:
                conn.close()
        results["password_hashed_in_sqlite"] = not plain_leak

        r_bad_login = await client.post("/api/auth/login", json={"email": email_a, "password": "WrongPassword"})
        results["bad_login_401"] = r_bad_login.status_code == 401

        r_login_a = await client.post("/api/auth/login", json={"email": email_a, "password": pw_a})
        token_a = r_login_a.json().get("token") if r_login_a.status_code == 200 else None
        results["login_200_token"] = bool(token_a)
        headers_a = {"Authorization": f"Bearer {token_a}"} if token_a else {}

        r_invalid = await client.post("/api/tasks", json={"title": ""}, headers=headers_a)
        results["validation_empty_title_400"] = r_invalid.status_code == 400

        r_create = await client.post("/api/tasks", json={"title": "User A Private Task"}, headers=headers_a)
        created = r_create.json() if r_create.status_code in (200, 201) else {}
        tid = created.get("id")
        results["crud_create"] = bool(tid)

        r_list = await client.get("/api/tasks", headers=headers_a)
        results["crud_read"] = r_list.status_code == 200 and any(t.get("id") == tid for t in r_list.json())

        # Cross-user task isolation check (User B cannot see/modify/delete User A's task)
        r_reg_b = await client.post("/api/auth/register", json={"email": "user_b@aivo.local", "password": "SecurePassB2!"})
        token_b = r_reg_b.json().get("token") if r_reg_b.status_code in (200, 201) else None
        headers_b = {"Authorization": f"Bearer {token_b}"} if token_b else {}
        r_b_list = await client.get("/api/tasks", headers=headers_b)
        b_cannot_read = r_b_list.status_code == 200 and not any(t.get("id") == tid for t in r_b_list.json())
        r_b_patch = await client.patch(f"/api/tasks/{tid}", json={"completed": True}, headers=headers_b)
        r_b_del = await client.delete(f"/api/tasks/{tid}", headers=headers_b)
        results["cross_user_isolation"] = bool(
            b_cannot_read and r_b_patch.status_code in (403, 404) and r_b_del.status_code in (403, 404)
        )

        r_patch = await client.patch(f"/api/tasks/{tid}", json={"completed": True}, headers=headers_a)
        results["crud_update"] = r_patch.status_code == 200

        r_del = await client.delete(f"/api/tasks/{tid}", headers=headers_a)
        results["crud_delete"] = r_del.status_code in (200, 204)

    results["all_pass"] = all(v is True for v in results.values())
    return results


async def run_browser_e2e(base_url: str) -> dict[str, Any]:
    """Real Playwright Chromium E2E:
    register -> logout -> invalid login rejected -> valid login -> create -> update -> reload persist -> delete -> logout.
    """
    page = await browser_engine._ensure_page()
    await page.set_viewport_size({"width": 1280, "height": 800})
    await page.goto(base_url, wait_until="networkidle")
    out: dict[str, Any] = {}
    email = "browser_owner@aivo.local"
    pw = "BrowserPass123!"
    task_text = "Real DB Persist Task"

    try:
        # 1. Switch to Register if toggle exists
        reg_toggle = page.locator("button:has-text('Register'), button:has-text('Sign Up'), button:has-text('Create Account')").first
        if await reg_toggle.count() > 0:
            await reg_toggle.click()
            await page.wait_for_timeout(150)

        await page.locator("input[type='email'], input[placeholder*='email' i]").first.fill(email)
        await page.locator("input[type='password']").first.fill(pw)
        await page.locator("button[type='submit']").first.click()
        await page.wait_for_timeout(600)
        out["registered_and_entered_dashboard"] = (await page.locator("input[type='password']").count()) == 0

        # 2. Logout
        logout_btn = page.locator("button:has-text('Logout'), button:has-text('Log out'), button:has-text('Sign out')").first
        await logout_btn.click()
        await page.wait_for_timeout(300)
        out["logout_after_register"] = (await page.locator("input[type='password']").count()) > 0

        # 3. Reject invalid login credentials
        login_toggle = page.locator("button:has-text('Login'), button:has-text('Log in'), button:has-text('Sign In')").first
        if await login_toggle.count() > 0:
            await login_toggle.click()
            await page.wait_for_timeout(150)
        await page.locator("input[type='email'], input[placeholder*='email' i]").first.fill(email)
        await page.locator("input[type='password']").first.fill("WrongPass999!")
        await page.locator("button[type='submit']").first.click()
        await page.wait_for_timeout(450)
        out["invalid_login_rejected"] = (await page.locator("input[type='password']").count()) > 0

        # 4. Login with valid credentials
        await page.locator("input[type='password']").first.fill(pw)
        await page.locator("button[type='submit']").first.click()
        await page.wait_for_timeout(600)
        out["valid_login_succeeded"] = (await page.locator("input[type='password']").count()) == 0

        # 5. Create a task
        task_inp = page.locator("input[type='text'], input:not([type='password']):not([type='email']):not([type='checkbox'])").first
        await task_inp.fill(task_text)
        await page.locator("button[type='submit'], button:has-text('Add')").first.click()
        await page.wait_for_timeout(450)
        out["task_created"] = task_text in (await page.inner_text("body"))

        # 6. Update task (toggle checkbox)
        chk = page.locator("input[type='checkbox']").first
        if await chk.count() > 0:
            await chk.click()
            await page.wait_for_timeout(350)
            out["task_updated"] = await chk.is_checked()
        else:
            out["task_updated"] = False

        # 7. Reload and confirm database-backed persistence
        await page.reload(wait_until="networkidle")
        await page.wait_for_timeout(500)
        body_reload = await page.inner_text("body")
        out["persisted_after_reload"] = task_text in body_reload

        # 8. Delete the task
        del_btn = page.locator("button:has-text('Delete'), button:has-text('Remove'), button[aria-label*='delete' i]").first
        if await del_btn.count() > 0:
            await del_btn.click()
            await page.wait_for_timeout(450)
            out["task_deleted"] = task_text not in (await page.inner_text("body"))
        else:
            out["task_deleted"] = False

        # 9. Final logout / protected route check
        logout_btn = page.locator("button:has-text('Logout'), button:has-text('Log out'), button:has-text('Sign out')").first
        if await logout_btn.count() > 0:
            await logout_btn.click()
            await page.wait_for_timeout(300)
            out["final_logout"] = (await page.locator("input[type='password']").count()) > 0
        else:
            out["final_logout"] = False
    except Exception as exc:
        out["error"] = str(exc)

    required_keys = (
        "registered_and_entered_dashboard",
        "invalid_login_rejected",
        "valid_login_succeeded",
        "task_created",
        "task_updated",
        "persisted_after_reload",
        "task_deleted",
        "final_logout",
    )
    out["all_pass"] = all(bool(out.get(k)) for k in required_keys)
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
        # Stage 1-3: Generate & validate ALL 7 required files + frontend auth/CRUD
        await fullstack_store.advance_stage(tid, "project_generation", completed_stage="planning")
        gen = await generate_fullstack_project_files(tid, CHALLENGE_PROMPT, ws, STACK_HINT, max_attempts=3)
        report["generation"] = gen

        # Stage 4: Real npm install & vite build
        await fullstack_store.advance_stage(tid, "dependency_installation", completed_stage="project_generation")
        t_npm = time.perf_counter()
        npm_inst = run_workspace_npm(["install"], ws, timeout_seconds=180)
        report["npm_install"] = {"status": npm_inst["status"], "latency_ms": round((time.perf_counter() - t_npm) * 1000.0, 2)}
        if npm_inst["status"] != "ok":
            raise RuntimeError(f"npm install failed: {npm_inst.get('output', '')[-800:]}")

        t_build = time.perf_counter()
        npm_build = run_workspace_npm(["run", "build"], ws, timeout_seconds=120)
        if npm_build["status"] != "ok":
            fix = await diagnose_and_patch(tid, ws, npm_build.get("output", ""), gen["files"], attempt=1)
            report["build_auto_fix"] = fix
            if "package.json" in (fix.get("applied") or []):
                run_workspace_npm(["install"], ws, timeout_seconds=180)
            npm_build = run_workspace_npm(["run", "build"], ws, timeout_seconds=120)
        report["vite_build"] = {"status": npm_build["status"], "latency_ms": round((time.perf_counter() - t_build) * 1000.0, 2)}
        if npm_build["status"] != "ok":
            raise RuntimeError(f"vite build failed: {npm_build.get('output', '')[-800:]}")

        # Stage 5: Launch real Express + SQLite server on 127.0.0.1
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
        if not await server_proc.wait_for_health(f"{base_url}/api/health", timeout_seconds=15.0):
            raise RuntimeError(f"Backend failed health check. Logs: {server_proc.read_logs()}")

        # Stage 6: Real HTTP API auth/hash/isolation/validation/CRUD tests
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

        # Stage 8: Source-level defect injection -> rebuild -> detect -> patch SOURCE -> rebuild -> re-verify
        await fullstack_store.advance_stage(tid, "self_correction", completed_stage="visual_qa")
        src_index = ws / "index.html"
        orig_src = src_index.read_text(encoding="utf-8")
        broken_src = orig_src.replace("</title>", "</title><script src='/source_defect_404.js'></script>") if "</title>" in orig_src else orig_src
        src_index.write_text(broken_src, encoding="utf-8")
        run_workspace_npm(["run", "build"], ws, timeout_seconds=120)

        qa_broken = await inspect_page_visual_qa(base_url, tag="g1_src_broken", out_dir=qa_dir)
        patch_res = await diagnose_and_patch(tid, ws, json.dumps(qa_broken["defects"]), ["index.html"], attempt=1)
        rebuild_after_fix = run_workspace_npm(["run", "build"], ws, timeout_seconds=120)
        qa_fixed = await inspect_page_visual_qa(base_url, tag="g1_src_fixed", out_dir=qa_dir)
        diff = compute_image_diff_percent(qa_broken["screenshots"]["desktop"], qa_fixed["screenshots"]["desktop"])

        report["source_defect_correction"] = {
            "target_file": "index.html",
            "injected_defect_detected": not qa_broken["pass"],
            "broken_score": qa_broken["score"],
            "patch_applied": patch_res.get("applied"),
            "rebuild_after_fix_status": rebuild_after_fix["status"],
            "fixed_pass": qa_fixed["pass"],
            "fixed_score": qa_fixed["score"],
            "fixed_defects": qa_fixed["defects"],
            "pixel_diff_percent": diff.get("changed_percent"),
        }

        # Stage 9: Real Playwright Chromium browser auth + CRUD + reload persistence
        await fullstack_store.advance_stage(tid, "final_verification", completed_stage="self_correction")
        browser_res = await run_browser_e2e(base_url)
        report["browser_e2e"] = browser_res

        overall = bool(
            api_res.get("all_pass")
            and not qa_broken["pass"]
            and rebuild_after_fix["status"] == "ok"
            and qa_fixed["pass"]
            and browser_res.get("all_pass")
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
