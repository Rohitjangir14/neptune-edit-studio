# Neptune Edit Studio

Neptune is a local-first editor for short-form video. It combines a browser timeline with clip editing, speech-to-text captions, preview, and export.

## Editor preview

![Neptune editor showing an imported eight-second synthetic clip, preview, caption presets, and audio timeline](docs/demo/editor.png)

[Download the synthetic MP4](docs/demo/neptune-demo.mp4) and choose **Import** in the editor to try the same clip.

## Run locally

Install Python and FFmpeg and put FFmpeg on your PATH. From the repository root, create and activate a virtual environment, then run the following.

```sh
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> and import a clip you have permission to use. Faster-Whisper may download models on first use. Pixabay search is optional and reads `PIXABAY_API_KEY` from the environment.

Keep the server on loopback. The application is designed for a local workspace.

## Architecture

| Component | Responsibility |
| --- | --- |
| [app.py](app.py) and [static/](static/) | FastAPI routes and the JavaScript and Canvas editing interface. |
| [editing_core/](editing_core/) | Typed edits, timeline-to-source mapping, and revision checks. |
| [project_manager.py](project_manager.py) | Durable project and recovery state. |
| [transcribe_service.py](transcribe_service.py) and [job_manager.py](job_manager.py) | Transcription, background task state, and cancellation. |
| [export_engine.py](export_engine.py) and [performance_pipeline/](performance_pipeline/) | Frame composition, audio mixing, and export with FFmpeg and PyAV. |

The preview and export paths share the timeline-to-source mapping. That keeps the selected source range consistent even when the browser and native renderer present it differently.

## Release scope

This source snapshot includes the editor, core packages, and configuration. It starts with an empty workspace. Bundled sample footage, reference libraries, private project files, generated previews, model weights, and machine-specific optional components are outside this release.

The release smoke check ran on Windows with Python 3.14. It checked the empty starting project, imported the synthetic clip through the browser, and reopened the editor. The project retained its eight-second duration, and the video endpoint supported byte-range playback. End-to-end GPU rendering and optional model features still need release-specific verification.

[Read the engineering case study](https://github.com/Rohitjangir14/project-case-studies/blob/main/neptune-edit-studio.md).
