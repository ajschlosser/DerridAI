/*
 * This file is part of DerridAI, a cELF-compliant research workspace
 * Copyright © 2026  Aaron John Schlosser, PhD
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as
 * published by the Free Software Foundation, either version 3 of the
 * License, or (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */

import { currentAccountScopedBrowserStorageKey } from "../domain/browserStorageScope";

export interface StoredHttpError {
  timestamp: string;
  method: string;
  path: string;
  status: number;
  statusText: string;
  message: string;
  responseBody: string;
}

const HTTP_ERROR_STORAGE_KEY = "derridai.httpErrors.v1";

export class ApiError extends Error {
  status: number;
  statusText: string;
  payload: unknown;
  responseBody: string;
  requestPath: string;
  requestMethod: string;
  fullMessage: string;
  constructor(
    message: string,
    status: number,
    payload: unknown = null,
    context: Partial<ApiError> = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.statusText = String(context.statusText || "");
    this.payload = payload;
    this.responseBody = String(context.responseBody || "");
    this.requestPath = String(context.requestPath || "");
    this.requestMethod = String(context.requestMethod || "GET");
    this.fullMessage = String(context.fullMessage || message);
  }
}

function storeHttpError(entry: StoredHttpError) {
  try {
    const storageKey = currentAccountScopedBrowserStorageKey(HTTP_ERROR_STORAGE_KEY);
    const parsed = JSON.parse(localStorage.getItem(storageKey) || "[]");
    const rows = Array.isArray(parsed) ? parsed : [];
    rows.unshift(entry);
    localStorage.setItem(storageKey, JSON.stringify(rows.slice(0, 50)));
  } catch {
    /* diagnostics must never break the request path */
  }
}

export function recentHttpErrors(): StoredHttpError[] {
  try {
    const storageKey = currentAccountScopedBrowserStorageKey(HTTP_ERROR_STORAGE_KEY);
    const parsed = JSON.parse(localStorage.getItem(storageKey) || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function fullDetail(payload: unknown, text: string, statusText: string): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail.trim();
    if (Array.isArray(detail))
      return detail
        .map((item) => {
          if (item && typeof item === "object") {
            const row = item as { loc?: unknown; msg?: unknown; message?: unknown };
            const location = Array.isArray(row.loc) ? row.loc.join(".") : "";
            const message = row.msg ?? row.message ?? JSON.stringify(item);
            return location ? `${location}: ${String(message)}` : String(message);
          }
          return String(item);
        })
        .filter(Boolean)
        .join("; ");
    if (detail && typeof detail === "object") {
      const row = detail as { message?: unknown; error?: unknown; detail?: unknown };
      if (row.message ?? row.error ?? row.detail)
        return String(row.message ?? row.error ?? row.detail);
      try {
        return JSON.stringify(detail);
      } catch {
        /* no-op */
      }
    }
  }
  return text.trim() || statusText || "Request failed";
}

const DEFAULT_REQUEST_TIMEOUT_MS = 30_000;

/**
 * `timeoutMs` overrides the default abort for requests known to do long
 * synchronous work. A caller-supplied `signal` takes over cancellation — no
 * default timeout is armed — unless the call also passes an explicit
 * `timeoutMs`; then the timeout is composed with the caller's signal and
 * either side may abort the request.
 */
export async function apiRequest<T>(
  path: string,
  { timeoutMs, ...init }: RequestInit & { timeoutMs?: number } = {},
): Promise<T> {
  const method = String(init.method || "GET").toUpperCase();
  let response: Response;
  const effectiveTimeoutMs = timeoutMs ?? (init.signal ? null : DEFAULT_REQUEST_TIMEOUT_MS);
  const timeoutController = effectiveTimeoutMs === null ? null : new AbortController();
  const timeoutId =
    timeoutController === null || effectiveTimeoutMs === null
      ? null
      : setTimeout(() => timeoutController.abort(), effectiveTimeoutMs);
  // With a caller signal and an armed timeout, aborting either ends the
  // request: mirror caller cancellation into the timeout controller.
  let mirrorCallerAbort: (() => void) | null = null;
  if (init.signal && timeoutController) {
    if (init.signal.aborted) timeoutController.abort();
    else {
      mirrorCallerAbort = () => timeoutController.abort();
      init.signal.addEventListener("abort", mirrorCallerAbort, { once: true });
    }
  }
  try {
    const isFormData = typeof FormData !== "undefined" && init.body instanceof FormData;
    const headers = new Headers(init.headers || {});
    if (!isFormData && !headers.has("Content-Type"))
      headers.set("Content-Type", "application/json");
    response = await fetch(path, {
      ...init,
      headers,
      signal: timeoutController?.signal ?? init.signal,
    });
  } catch (cause) {
    // A deliberately cancelled request is not a failure worth recording.
    if (init.signal?.aborted) throw cause;
    const timedOut =
      Boolean(timeoutController?.signal.aborted) &&
      cause instanceof DOMException &&
      cause.name === "AbortError";
    const detail =
      timedOut && effectiveTimeoutMs !== null
        ? `timed out after ${effectiveTimeoutMs / 1000}s`
        : cause instanceof Error
          ? cause.message
          : String(cause);
    const message = `Network error · ${detail}`;
    storeHttpError({
      timestamp: new Date().toISOString(),
      method,
      path,
      status: 0,
      statusText: "Network error",
      message,
      responseBody: "",
    });
    throw new ApiError(message, 0, null, {
      requestPath: path,
      requestMethod: method,
      fullMessage: message,
    });
  } finally {
    if (timeoutId) clearTimeout(timeoutId);
    if (mirrorCallerAbort) init.signal?.removeEventListener("abort", mirrorCallerAbort);
  }

  const text = await response.text();
  let payload: unknown = {};
  try {
    payload = text ? JSON.parse(text) : {};
  } catch {
    payload = { detail: text };
  }

  if (!response.ok) {
    const detail = fullDetail(payload, text, response.statusText);
    const message = `HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ""} · ${detail}`;
    storeHttpError({
      timestamp: new Date().toISOString(),
      method,
      path,
      status: response.status,
      statusText: response.statusText,
      message,
      responseBody: text,
    });
    throw new ApiError(message, response.status, payload, {
      statusText: response.statusText,
      responseBody: text,
      requestPath: path,
      requestMethod: method,
      fullMessage: message,
    });
  }
  return payload as T;
}
