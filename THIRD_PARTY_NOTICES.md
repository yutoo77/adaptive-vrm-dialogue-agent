# Third-Party Notices

This repository's source code is licensed under the [MIT License](LICENSE). That license does not replace the terms of third-party software, voice libraries, VRM models, or other assets used with the application.

No `node_modules`, Python virtual environment, VOICEVOX Engine, generated voice, speech-recognition model, or VRM model is distributed in this repository.

## Direct runtime dependencies

| Component | Version | License | Project |
| --- | ---: | --- | --- |
| `@pixiv/three-vrm` | 3.5.5 | MIT | [pixiv/three-vrm](https://github.com/pixiv/three-vrm) |
| `three` | 0.185.1 | MIT | [mrdoob/three.js](https://github.com/mrdoob/three.js) |
| `react`, `react-dom` | 19.3.1 | MIT | [React](https://github.com/facebook/react) |
| `@mediapipe/tasks-vision` | 1.2.3 | Apache-2.0 | [MediaPipe source and license](https://github.com/google-ai-edge/mediapipe/blob/master/LICENSE) |
| FastAPI | 0.141.1 | MIT | [fastapi/fastapi](https://github.com/fastapi/fastapi) |
| faster-whisper | 1.2.1 | MIT | [SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper) |
| HTTPX | 0.28.1 | BSD-3-Clause | [encode/httpx](https://github.com/encode/httpx) |
| HTTPX2 | 2.12.0 | BSD-3-Clause | [HTTPX2 distribution](https://pypi.org/project/httpx2/2.12.0/) |
| OpenAI Python SDK | 3.0.0 | Apache-2.0 | [openai/openai-python](https://github.com/openai/openai-python) |
| python-multipart | 0.0.32 | Apache-2.0 | [Kludex/python-multipart](https://github.com/Kludex/python-multipart) |
| Uvicorn | 0.52.1 | BSD-3-Clause | [encode/uvicorn](https://github.com/encode/uvicorn) |

Development tools and transitive packages remain subject to the licenses declared by their respective distributions. The frontend dependency tree is locked in `frontend/package-lock.json`. Backend requirements pin the listed packages, not the complete transitive tree.

Hand Landmarker and Face Landmarker `.task` weights are supplied separately ([hand model card](https://huggingface.co/litert-community/MediaPipe-HandLandmarker-Full#license-and-citation), [official Face Landmarker documentation](https://developers.google.com/edge/mediapipe/solutions/vision/face_landmarker?tab=Web)). Optional [Qwen3.5 models](https://ollama.com/library/qwen3.5) are downloaded and run by local Ollama. Model weights, raw evaluation artifacts and generated audio are not distributed here.

## Original interface artwork

The dialogue scene uses an original daylight room illustration made with OpenAI's built-in image generation tool: `frontend/src/assets/day-room.jpg`. Its near desk edge and background are composited around a live VRM, not a picture of a character. The artwork is original to this project. No reference-product images or character models are bundled.

## VOICEVOX and 冥鳴ひまり

VOICEVOX is optional local software and is not bundled. When the default speaker is used in a published recording or demo, the required credit is:

> VOICEVOX:冥鳴ひまり

Consult both the [VOICEVOX software terms](https://voicevox.hiroshiba.jp/term/) and the [VOICEVOX:冥鳴ひまり terms](https://www.meimeihimari.com/terms-of-use) before publishing generated audio.

The voice settings panel can select other locally installed speaking voices and displays the selected voice's credit. This does not grant permission to publish every voice library: consult the selected library's own terms before publishing its generated audio. No voice libraries or generated previews are bundled by this feature.

## VRM model and screenshots

The `AvatarSample_A` VRM used for local verification is not bundled. The application screenshots show the sample model with synthetic dialogue and example data. The official conditions permit using images and videos of the sample model and do not require attribution; attribution is included voluntarily:

> AvatarSample_A © pixiv Inc. / pixiv VRoid Project

See the [official AvatarSample A–Z conditions](https://vroid.pixiv.help/hc/ja/articles/4402394424089-AvatarSample-A-Z). Users who load another VRM are responsible for checking that model's terms.
