# Third-party notices

## AutoSlicer-v2

VTuber SongCut uses [AutoSlicer-v2](https://github.com/anAtheist987/AutoSlicer-v2) by anAtheist987 for model training and singer-specific singing detection. Its source is maintained separately; the compatibility patch in this repository contains portions of that project.

The upstream MIT notice is reproduced below. Pretrained weights, recordings, fonts, and other third-party assets retain their own terms. Runtime packages include their dependency notices with the distribution.

```text
MIT License

Copyright (c) 2026 anAtheist987

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Optional live recorder

Server recording integration uses the separately deployed [BililiveRecorder](https://github.com/BililiveRecorder/BililiveRecorder) 2.20.0 container and its documented REST/Webhook APIs. BililiveRecorder is licensed under GPL-3.0; its code is not copied into this repository or the desktop bundle. Preserve the recorder's own license and source notices when distributing that component. See [recording deployment](docs/RECORDING.md).

## AI development tooling

Project-local Trellis tooling and templates originate from [mindfold-ai/Trellis](https://github.com/mindfold-ai/Trellis), npm `@mindfoldhq/trellis` 0.6.17 (AGPL-3.0-only). The upstream license is retained in `.trellis/LICENSE`. Workflow, skills, and specification navigation have been adapted to reference this project's existing documentation. These files are development tooling and are separate from the application's runtime.

The project-local Ponytail core skill originates from [DietrichGebert/ponytail](https://github.com/DietrichGebert/ponytail), commit `96608e078b2d5ea607c5c3b8b5a54d1c1fba6846` (MIT). Its upstream license is retained in `.agents/skills/ponytail/LICENSE`.
