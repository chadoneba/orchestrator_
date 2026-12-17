import os
import requests
from flask import Blueprint, render_template, jsonify, request, current_app

from models import Session, PresentationMatching
from api_helpers import _records_folder, _ready_folder, build_join_remux_payload
from config import ConfigKey

run_bp = Blueprint("runservice", __name__, url_prefix="/run")


def _call(method, path, **kwargs):
    """Универсальный вызов внешнего API. Возвращает (json, None) или (None, error)."""
    run_service_url = current_app.config[ConfigKey.RUN_SERVICE_URL]
    url = f"{run_service_url}{path}"
    try:
        r = requests.request(method, url, timeout=15, **kwargs)
        r.raise_for_status()
        return r.json(), None
    except requests.exceptions.RequestException as e:
        return None, str(e)


def _duration_to_seconds(value):
    """'HH:MM:SS' или 'MM:SS' -> секунды (float)."""
    if not value:
        return 0.0
    parts = [float(p) for p in str(value).split(":")]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0]


def build_logo_hstask_payload(session):
    
    config_path = os.path.join(_ready_folder(session), f"{session.external_id}.mp4")

    logo_path = current_app.config[ConfigKey.LOGO_PATH]

    pm = PresentationMatching.query.filter_by(session_id=session.id).first()
    if pm is None or not pm.config_dir:
        return None

    config_path = os.path.join(pm.config_dir, "config.json")
    if not os.path.exists(config_path):
        return None

    return {
        "task_type": "slide_match_render",
        "params": {
            "logo_path": logo_path,
            "config_path": config_path,
        },
    }



def build_logo_payload(session):
    """Сессия -> тело POST /queue (QueueCreate + task_uid). None, если нет клипов."""
    clips = [c for c in session.clips if c.file_path]
    if not clips:
        return None

    records = _records_folder(session)
    segments = []
    total = 0.0

    for clip in clips:
        segments.append({
            "path": os.path.join(records, clip.file_path),
            "start": clip.start_time or "00:00:00",
            "duration": clip.duration or "00:00:00",
        })
        total += _duration_to_seconds(clip.duration)

    output_path = os.path.join(_ready_folder(session), f"{session.external_id}.mp4")

    logo_path = current_app.config[ConfigKey.LOGO_PATH]

    payload = {
        "task_type": "transcode_logo_with_prepare",
        "params": {
            "segments": segments,
            "logo_path": logo_path,
            "output_path": output_path,
            "total_duration": total,
        },
    }

    # task_uid = external_id сессии (строка). None -> сервис сгенерирует сам.
    if session.external_id is not None:
        payload["task_uid"] = str(session.external_id)

    return payload


# ------------------------------------------------------------------
# Страница просмотра очереди
# ------------------------------------------------------------------
@run_bp.route("/")
def queue_page():
    return render_template("runservice_queue.html")


# ------------------------------------------------------------------
# API-прокси к внешнему сервису
# ------------------------------------------------------------------
@run_bp.route("/api/queue")
def api_queue():
    data, err = _call("GET", "/queue")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/worker/status")
def api_worker_status():
    data, err = _call("GET", "/worker/status")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/worker/pause", methods=["POST"])
def api_worker_pause():
    data, err = _call("POST", "/worker/pause")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/worker/resume", methods=["POST"])
def api_worker_resume():
    data, err = _call("POST", "/worker/resume")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/task/<string:task_uid>/progress")
def api_progress(task_uid):
    data, err = _call("GET", f"/queue/{task_uid}/progress")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/task/<string:task_uid>/cancel", methods=["POST"])
def api_cancel(task_uid):
    data, err = _call("DELETE", f"/queue/{task_uid}")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


# ------------------------------------------------------------------
# Отправка сессии во внешнюю очередь
# ------------------------------------------------------------------
@run_bp.route("/api/send/<int:session_id>", methods=["POST"])
def api_send(session_id):
    session = Session.query.get_or_404(session_id)
    payload = build_logo_payload(session)
    if payload is None:
        return jsonify({"error": "Нет клипов с file_path"}), 400
    data, err = _call("POST", "/queue", json=payload)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)

# ------------------------------------------------------------------
# История выполненных задач
# ------------------------------------------------------------------
@run_bp.route("/api/history")
def api_history():
    data, err = _call("GET", "/history")
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/history/clear", methods=["POST"])
def api_history_clear():
    body = request.get_json(silent=True) or {}
    before = body.get("before")
    if not before:
        return jsonify({"error": "before (ISO-дата) обязателен"}), 400
    data, err = _call("DELETE", f"/history?before={before}")
    if err:
        return jsonify({"error": err}), 502
    # DELETE /history возвращает пустое тело или {}
    return jsonify(data if data is not None else {"ok": True})

@run_bp.route("/api/send-join/<int:session_id>", methods=["POST"])
def api_send_join(session_id):
    session = Session.query.get_or_404(session_id)
    payload = build_join_remux_payload(session)
    if payload is None:
        return jsonify({"error": "Нет pending ConcatJob с ≥2 MTS-файлами"}), 400
    data, err = _call("POST", "/queue", json=payload)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)

@run_bp.route("/api/open-match-editor/<int:session_id>", methods=["POST"])
def api_open_match_editor(session_id):
    session = Session.query.get_or_404(session_id)
    pm = PresentationMatching.query.filter_by(session_id=session.id).first()
    config_dir = pm.config_dir if pm else None
    
    if not config_dir: 
        return jsonify({"error": "config.json не найден"}), 404
        
    config_path = os.path.join(config_dir, "config.json")
    
    if not os.path.exists(config_path):
        return jsonify({"error": "config.json не найден"}), 404
    run_service_url = current_app.config[ConfigKey.MATCH_SERVICE_URL]
    return jsonify({"url":"/".join([run_service_url,"load",str(session_id)])})
    


@run_bp.route("/api/get_match/<int:session_id>", methods=["POST", "GET"])
def api_match_editor_callback(session_id):
    """Запускает внешний сервис анализа/распознавания, возвращает ссылку."""
    pm = PresentationMatching.query.filter_by(session_id=session_id).first()
    config_dir = pm.config_dir if pm else None
    
    if not config_dir: 
        return jsonify({"error": "config.json не найден"}), 404
        
    config_path = os.path.join(config_dir, "config.json")
    
    if not os.path.exists(config_path):
        return jsonify({"error": "config.json не найден"}), 404

    return jsonify({"path": config_path})

    
@run_bp.route("/api/send-match/<int:session_id>", methods=["POST"])
def api_send_match(session_id):
    session = Session.query.get_or_404(session_id)
    payload = build_logo_hstask_payload(session)

    if payload is None:
        return jsonify({"Нет конфига"}), 400
    data, err = _call("POST", "/queue", json=payload)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)


@run_bp.route("/api/match_slides/<int:session_id>", methods=["POST"])
def api_send_slide_match(session_id):
    """Отправляет 50/50 в очередь как slide_match (config.json из PresentationMatching)."""
    session = Session.query.get_or_404(session_id)

    pm = PresentationMatching.query.filter_by(session_id=session.id).first()
    if pm is None or not pm.config_dir:
        return jsonify({"error": "Нет config.json (вкладка 50/50 не инициализирована)"}), 400

    config_path = os.path.join(pm.config_dir, "config.json")
    if not os.path.exists(config_path):
        return jsonify({"error": "config.json не найден"}), 400

    payload = {
        "task_type": "slide_match",
        "params": {
            "config_path": config_path,
        },
    }

    data, err = _call("POST", "/queue", json=payload)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(data)



