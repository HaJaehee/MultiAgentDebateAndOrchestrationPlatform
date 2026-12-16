"""Mermaid 다이어그램 하나를 담은 독립 실행형 HTML 문서(줌·패닝, 테마 전환, 이미지 저장)를 만듭니다.

그려 둔 SVG 를 주면 문서에 그대로 심어 인터넷 없이 열리고, 없으면 CDN 렌더러로 돌아갑니다.
SVG 를 캔버스용 사본으로 정리하는 브라우저 함수(`SVG_SANITIZE_JS`)는 산출물 창도 함께 씁니다.
"""

import html
import json
from datetime import datetime
from typing import Optional


def _clean_title_for_export(title: str, default: str = "architecture_diagram") -> str:
    """제목을 파일 이름으로 쓸 수 있게 다듬습니다 (HTML 안의 저장 버튼용)."""
    cleaned = "".join(
        c for c in (title or "") if c.isalnum() or c in ("-", "_", " ")
    ).strip().replace(" ", "_")
    return cleaned or default


# 그려진 Mermaid SVG 를 캔버스에 옮길 수 있는 사본으로 바꾸는 브라우저 함수
# `madoSanitizeSvgForCanvas(svgElement)`.
#
# 캔버스는 바깥 자원(`@import`, `@font-face`, 바깥 `<image>`)이나 SVG 안의 HTML
# (`foreignObject`)이 섞인 그림을 그리면 오염되어 PNG 로 꺼낼 수 없습니다. 그래서
# 바깥 자원을 걷고, 노드 글자는 순수 SVG `<text>`/`<tspan>` 으로 다시 씁니다.
#
# 산출물 창(`app/ui/mermaid_export.py`)과 내려받는 독립 HTML(아래
# `generate_mermaid_standalone_html`)이 이 한 벌을 함께 씁니다. f-문자열이 아니므로
# 중괄호를 겹쳐 쓰지 않습니다 — f-문자열 안에 `{SVG_SANITIZE_JS}` 로 넣어도 값은
# 그대로 들어갑니다.
SVG_SANITIZE_JS = """
function madoSanitizeSvgForCanvas(svgElement) {
    const clone = svgElement.cloneNode(true);
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('xmlns:xlink', 'http://www.w3.org/1999/xlink');

    // 1. 바깥 CSS(@import, @font-face)를 걷습니다.
    clone.querySelectorAll('style').forEach(function(styleTag) {
        let css = styleTag.textContent || '';
        css = css.replace(/@import\\s+url\\([^)]+\\);?/gi, '');
        css = css.replace(/@font-face[^{]*\\{[^}]*\\}/gi, '');
        styleTag.textContent = css;
    });

    // 2. <foreignObject> 를 순수 SVG <text>/<tspan> 으로 바꿉니다.
    clone.querySelectorAll('foreignObject').forEach(function(fo) {
        const x = parseFloat(fo.getAttribute('x') || 0);
        const y = parseFloat(fo.getAttribute('y') || 0);
        const width = parseFloat(fo.getAttribute('width') || 0);
        const height = parseFloat(fo.getAttribute('height') || 0);
        const textContent = (fo.textContent || '').trim();
        if (!textContent) { fo.remove(); return; }

        const textElem = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        textElem.setAttribute('x', (x + width / 2).toString());
        textElem.setAttribute('y', (y + height / 2).toString());
        textElem.setAttribute('text-anchor', 'middle');
        textElem.setAttribute('dominant-baseline', 'central');
        textElem.setAttribute('alignment-baseline', 'central');
        textElem.setAttribute('fill', '#0f172a');
        textElem.setAttribute('font-family', '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif');
        textElem.setAttribute('font-size', '13px');
        textElem.setAttribute('font-weight', '500');

        const lines = textContent.split(/\\r?\\n/).map(function(l) { return l.trim(); }).filter(Boolean);
        if (lines.length > 1) {
            const lineHeight = 16;
            const startY = y + height / 2 - ((lines.length - 1) * lineHeight) / 2;
            textElem.textContent = '';
            lines.forEach(function(line, idx) {
                const tspan = document.createElementNS('http://www.w3.org/2000/svg', 'tspan');
                tspan.setAttribute('x', (x + width / 2).toString());
                tspan.setAttribute('y', (startY + idx * lineHeight).toString());
                tspan.textContent = line;
                textElem.appendChild(tspan);
            });
        } else {
            textElem.textContent = textContent;
        }
        if (fo.parentNode) { fo.parentNode.replaceChild(textElem, fo); }
    });

    // 3. 바깥 주소를 가리키는 <image> 를 걷습니다.
    clone.querySelectorAll('image').forEach(function(img) {
        const href = img.getAttribute('href') || img.getAttribute('xlink:href') || '';
        if (href.startsWith('http://') || href.startsWith('https://')) {
            img.remove();
        }
    });

    return clone;
}
"""


# Mermaid 렌더러를 내려받는 곳. 여기에 닿지 못하면 다이어그램을 그릴 수 없으므로,
# 가능하면 브라우저가 이미 그려 둔 SVG 를 함께 실어 보내 이 주소를 아예 쓰지
# 않게 합니다 (`svg_content`).
MERMAID_CDN_URL = "https://cdn.jsdelivr.net/npm/mermaid@10/dist/mermaid.min.js"


def generate_mermaid_standalone_html(
    title: str,
    mermaid_code: str,
    svg_content: Optional[str] = None,
) -> str:
    """줌/패닝, 테마 토글, 다운로드 컨트롤이 포함된 단일 독립형 HTML 문서를 생성합니다.

    `svg_content` 에 **이미 렌더링된 SVG** 를 주면 그것을 문서에 그대로 심고
    CDN 스크립트를 아예 넣지 않습니다. 그래야 이름값을 합니다 — 예전에는
    파일 하나에 담겼을 뿐 열 때마다 인터넷으로 렌더러를 받아 와야 했고,
    폐쇄망이나 비행기 안에서 열면 흰 화면만 나왔습니다.

    SVG 를 못 구하면 CDN 을 쓰는 예전 방식으로 돌아가되, 렌더러가 없을 때
    **원본 소스를 읽을 수 있게** 남깁니다.
    """
    safe_title = html.escape(title or "Architecture Diagram")
    raw_mermaid = (mermaid_code or "").strip()
    escaped_mermaid = html.escape(raw_mermaid)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 파일명은 JS 문자열 리터럴 안으로 들어갑니다. HTML 이스케이프한 제목을 그대로
    # 쓰면 따옴표가 `&#x27;` 로 남아 파일 이름에 그대로 찍힙니다.
    js_filename = json.dumps(_clean_title_for_export(title))

    embedded_svg = (svg_content or "").strip()
    has_embedded_svg = bool(embedded_svg)

    # 렌더러가 필요 없으면 부르지 않습니다. 없는 주소를 붙들고 있을 이유가 없고,
    # 폐쇄망에서는 그 요청이 타임아웃까지 문서를 붙잡습니다.
    mermaid_script_tag = (
        ""
        if has_embedded_svg
        else f'    <!-- Mermaid CDN (SVG 를 심지 못했을 때만 씁니다) -->\n'
             f'    <script src="{MERMAID_CDN_URL}"></script>'
    )

    # Mermaid 태그 안의 원본은 **이스케이프해서** 넣습니다. Mermaid 는 요소의
    # textContent 를 읽으므로 실체는 그대로 복원되고, 그동안 `<`, `&` 가 들어간
    # 다이어그램(클래스 다이어그램의 제네릭, 라벨 안의 태그)이 HTML 파서에
    # 먹혀 통째로 사라지던 것이 막힙니다.
    svg_container = embedded_svg or f'<div class="mermaid">{escaped_mermaid}</div>'
    js_has_svg = "true" if has_embedded_svg else "false"

    html_template = f"""<!DOCTYPE html>
<html lang="ko">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{safe_title} - MADO Diagram Export</title>
{mermaid_script_tag}
    <style>
        :root {{
            --bg-color: #0f172a;
            --surface-color: #1e293b;
            --border-color: #334155;
            --text-main: #f8fafc;
            --text-muted: #94a3b8;
            --accent: #6366f1;
            --accent-hover: #4f46e5;
            --diagram-bg: #f8fafc;
            --diagram-border: #cbd5e1;
        }}
        [data-theme="light"] {{
            --bg-color: #f1f5f9;
            --surface-color: #ffffff;
            --border-color: #e2e8f0;
            --text-main: #0f172a;
            --text-muted: #64748b;
            --accent: #4f46e5;
            --accent-hover: #4338ca;
            --diagram-bg: #ffffff;
            --diagram-border: #cbd5e1;
        }}
        * {{
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
            background-color: var(--bg-color);
            color: var(--text-main);
            min-height: 100vh;
            display: flex;
            flex-direction: column;
            transition: background-color 0.2s ease, color 0.2s ease;
        }}
        header {{
            background-color: var(--surface-color);
            border-bottom: 1px solid var(--border-color);
            padding: 12px 24px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 12px;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }}
        .header-title {{
            display: flex;
            align-items: center;
            gap: 12px;
        }}
        .header-title h1 {{
            font-size: 1.1rem;
            font-weight: 700;
            color: var(--text-main);
        }}
        .badge {{
            background-color: var(--accent);
            color: #ffffff;
            font-size: 0.75rem;
            font-weight: 600;
            padding: 2px 8px;
            border-radius: 9999px;
            text-transform: uppercase;
        }}
        .header-meta {{
            font-size: 0.75rem;
            color: var(--text-muted);
        }}
        .toolbar {{
            display: flex;
            align-items: center;
            gap: 8px;
            flex-wrap: wrap;
        }}
        button {{
            background-color: var(--surface-color);
            color: var(--text-main);
            border: 1px solid var(--border-color);
            padding: 6px 12px;
            border-radius: 6px;
            font-size: 0.8rem;
            font-weight: 500;
            cursor: pointer;
            display: inline-flex;
            align-items: center;
            gap: 6px;
            transition: all 0.15s ease;
        }}
        button:hover {{
            background-color: var(--border-color);
        }}
        button.primary {{
            background-color: var(--accent);
            color: #ffffff;
            border-color: var(--accent);
        }}
        button.primary:hover {{
            background-color: var(--accent-hover);
        }}
        main {{
            flex: 1;
            display: flex;
            flex-direction: column;
            padding: 16px;
            position: relative;
            overflow: hidden;
        }}
        .view-container {{
            flex: 1;
            display: flex;
            background-color: var(--surface-color);
            border: 1px solid var(--border-color);
            border-radius: 10px;
            position: relative;
            overflow: hidden;
        }}
        #diagram-view {{
            flex: 1;
            display: flex;
            align-items: center;
            justify-content: center;
            background-color: var(--diagram-bg);
            border: 1px solid var(--diagram-border);
            margin: 12px;
            border-radius: 8px;
            overflow: hidden;
            position: relative;
            cursor: grab;
            user-select: none;
        }}
        #diagram-view:active {{
            cursor: grabbing;
        }}
        #diagram-content {{
            transform-origin: center center;
            transition: transform 0.05s ease-out;
            padding: 30px;
            display: inline-flex;
            justify-content: center;
            align-items: center;
            will-change: transform;
            /* 이 판은 테마와 상관없이 늘 밝습니다. 색을 물려받게 두면 다크 테마의
               흰 글자가 흰 배경에 얹혀, 렌더링이 실패했을 때 아무것도 안 보입니다
               (증상: "흰 백지만 나온다"). */
            color: #0f172a;
        }}
        #diagram-content .mermaid {{
            /* 렌더러가 없을 때 이 자리에 남는 것은 원본 Mermaid 소스입니다.
               읽을 수 있게 둡니다. */
            white-space: pre-wrap;
            text-align: left;
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.8rem;
            line-height: 1.55;
        }}
        #render-warning {{
            display: none;
            margin: 0 12px 12px;
            padding: 10px 14px;
            border: 1px solid #f59e0b;
            border-left-width: 4px;
            border-radius: 8px;
            background-color: rgba(245, 158, 11, 0.12);
            color: #fbbf24;
            font-size: 0.78rem;
            line-height: 1.5;
        }}
        #diagram-content svg {{
            display: block;
            max-width: none !important;
            height: auto;
        }}
        #code-view {{
            display: none;
            flex: 1;
            padding: 20px;
            overflow: auto;
            background-color: #090d16;
            color: #38bdf8;
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 0.85rem;
            line-height: 1.5;
            white-space: pre-wrap;
        }}
        .floating-controls {{
            position: absolute;
            bottom: 24px;
            right: 24px;
            display: flex;
            gap: 6px;
            background-color: rgba(15, 23, 42, 0.85);
            backdrop-filter: blur(8px);
            padding: 6px;
            border-radius: 8px;
            border: 1px solid var(--border-color);
            box-shadow: 0 4px 12px rgba(0,0,0,0.3);
            z-index: 10;
        }}
        .floating-controls button {{
            background: transparent;
            border: none;
            color: #f8fafc;
            padding: 6px 10px;
            font-size: 0.85rem;
        }}
        .floating-controls button:hover {{
            background-color: rgba(255, 255, 255, 0.15);
        }}
        .toast {{
            position: fixed;
            bottom: 30px;
            left: 50%;
            transform: translateX(-50%);
            background-color: #10b981;
            color: #ffffff;
            padding: 8px 16px;
            border-radius: 8px;
            font-size: 0.85rem;
            font-weight: 600;
            box-shadow: 0 4px 12px rgba(0,0,0,0.25);
            opacity: 0;
            transition: opacity 0.2s ease, transform 0.2s ease;
            pointer-events: none;
            z-index: 100;
        }}
        .toast.show {{
            opacity: 1;
            transform: translateX(-50%) translateY(-5px);
        }}
        footer {{
            padding: 8px 24px;
            font-size: 0.7rem;
            color: var(--text-muted);
            text-align: center;
            border-top: 1px solid var(--border-color);
            background-color: var(--surface-color);
        }}
    </style>
</head>
<body>
    <header>
        <div class="header-title">
            <span class="badge">Mermaid</span>
            <h1>{safe_title}</h1>
            <span class="header-meta">{now_str}</span>
        </div>
        <div class="toolbar">
            <button id="btn-toggle-view">📝 소스 보기</button>
            <button id="btn-copy-img" class="primary">📋 이미지 복사</button>
            <button id="btn-download-png">🖼️ PNG 저장</button>
            <button id="btn-download-svg">📐 SVG 저장</button>
            <button id="btn-theme">🌓 테마</button>
        </div>
    </header>

    <main>
        <div id="render-warning"></div>
        <div class="view-container">
            <div id="diagram-view">
                <div id="diagram-content">
                    {svg_container}
                </div>
            </div>
            <pre id="code-view"><code>{escaped_mermaid}</code></pre>
        </div>

        <div class="floating-controls" id="zoom-controls">
            <button id="btn-zoom-in" title="확대 (Zoom In)">➕ 확대</button>
            <button id="btn-zoom-reset" title="원래 크기 (100%)">100%</button>
            <button id="btn-zoom-out" title="축소 (Zoom Out)">➖ 축소</button>
            <button id="btn-zoom-fit" title="화면에 맞춤">⛶ 맞춤</button>
        </div>
    </main>

    <div id="toast" class="toast">클립보드에 복사되었습니다!</div>

    <footer>
        MADO (Multi-Agent Debate & Orchestration Platform) 산출물
    </footer>

    <script>
        // 렌더러 준비. **여기서 예외가 새면 아래의 툴바·줌·저장이 전부 죽습니다**
        // (예전에는 CDN 에 닿지 못하면 `mermaid is not defined` 한 줄로 스크립트가
        // 통째로 멈춰, 화면도 버튼도 아무것도 동작하지 않았습니다).
        const HAS_EMBEDDED_SVG = {js_has_svg};

        function showRenderWarning(msg) {{
            const box = document.getElementById('render-warning');
            if (!box) return;
            box.textContent = msg;
            box.style.display = 'block';
        }}

        if (!HAS_EMBEDDED_SVG) {{
            if (typeof mermaid === 'undefined') {{
                showRenderWarning(
                    '⚠️ Mermaid 렌더러를 불러오지 못했습니다 (인터넷 연결이 없거나 CDN 이 차단된 환경). '
                    + '아래에는 다이어그램 대신 원본 소스를 그대로 표시합니다. '
                    + '그림이 필요하면 인터넷이 되는 곳에서 다시 열거나, 앱에서 PNG/SVG 로 내려받으세요.'
                );
            }} else {{
                try {{
                    mermaid.initialize({{ startOnLoad: true, theme: 'default', securityLevel: 'loose' }});
                }} catch (err) {{
                    showRenderWarning('⚠️ Mermaid 초기화에 실패했습니다: ' + err);
                }}
            }}
        }}

        let currentScale = 1.0;
        let translateX = 0;
        let translateY = 0;
        let isDragging = false;
        let startX, startY;

        const diagramView = document.getElementById('diagram-view');
        const diagramContent = document.getElementById('diagram-content');
        const codeView = document.getElementById('code-view');
        const toast = document.getElementById('toast');

        function showToast(msg) {{
            toast.textContent = msg;
            toast.classList.add('show');
            setTimeout(() => toast.classList.remove('show'), 2000);
        }}

        function applyTransform() {{
            diagramContent.style.transform = `translate(${{translateX}}px, ${{translateY}}px) scale(${{currentScale}})`;
        }}

        function fitDiagram() {{
            const svg = diagramContent.querySelector('svg');
            if (!svg) {{
                currentScale = 1.0;
                translateX = 0;
                translateY = 0;
                applyTransform();
                return;
            }}
            const viewRect = diagramView.getBoundingClientRect();
            let svgW = svg.viewBox?.baseVal?.width || svg.clientWidth || parseFloat(svg.getAttribute('width')) || 800;
            let svgH = svg.viewBox?.baseVal?.height || svg.clientHeight || parseFloat(svg.getAttribute('height')) || 600;

            const padX = 60;
            const padY = 60;
            const availableW = Math.max(100, viewRect.width - padX);
            const availableH = Math.max(100, viewRect.height - padY);

            const scaleX = availableW / svgW;
            const scaleY = availableH / svgH;
            currentScale = Math.min(Math.max(Math.min(scaleX, scaleY), 0.1), 2.5);
            translateX = 0;
            translateY = 0;
            applyTransform();
        }}

        // Zoom Controls
        document.getElementById('btn-zoom-in').addEventListener('click', () => {{
            currentScale = Math.min(currentScale * 1.25, 10.0);
            applyTransform();
        }});
        document.getElementById('btn-zoom-out').addEventListener('click', () => {{
            currentScale = Math.max(currentScale / 1.25, 0.1);
            applyTransform();
        }});
        document.getElementById('btn-zoom-reset').addEventListener('click', () => {{
            currentScale = 1.0;
            translateX = 0;
            translateY = 0;
            applyTransform();
        }});
        document.getElementById('btn-zoom-fit').addEventListener('click', () => {{
            fitDiagram();
        }});

        // Mouse Wheel Zoom
        diagramView.addEventListener('wheel', (e) => {{
            e.preventDefault();
            const delta = e.deltaY > 0 ? 0.85 : 1.15;
            currentScale = Math.min(Math.max(currentScale * delta, 0.1), 10.0);
            applyTransform();
        }}, {{ passive: false }});

        // Drag to Pan
        diagramView.addEventListener('mousedown', (e) => {{
            if (e.target.closest('button')) return;
            isDragging = true;
            startX = e.clientX - translateX;
            startY = e.clientY - translateY;
        }});
        window.addEventListener('mousemove', (e) => {{
            if (!isDragging) return;
            translateX = e.clientX - startX;
            translateY = e.clientY - startY;
            applyTransform();
        }});
        window.addEventListener('mouseup', () => isDragging = false);

        // View Toggle (Diagram vs Code)
        let isCodeMode = false;
        const btnToggleView = document.getElementById('btn-toggle-view');
        const zoomControls = document.getElementById('zoom-controls');

        btnToggleView.addEventListener('click', () => {{
            isCodeMode = !isCodeMode;
            if (isCodeMode) {{
                diagramView.style.display = 'none';
                codeView.style.display = 'block';
                zoomControls.style.display = 'none';
                btnToggleView.textContent = '📊 다이어그램 보기';
            }} else {{
                diagramView.style.display = 'flex';
                codeView.style.display = 'none';
                zoomControls.style.display = 'flex';
                btnToggleView.textContent = '📝 소스 보기';
                setTimeout(fitDiagram, 50);
            }}
        }});

        // Theme Toggle
        let isLight = false;
        document.getElementById('btn-theme').addEventListener('click', () => {{
            isLight = !isLight;
            document.documentElement.setAttribute('data-theme', isLight ? 'light' : 'dark');
        }});

        // Initial Auto Fit after Mermaid finishes rendering
        setTimeout(fitDiagram, 400);

        // SVG / PNG Extraction Helper
        {SVG_SANITIZE_JS}

        function getSvgData() {{
            const svg = diagramContent.querySelector('svg');
            if (!svg) return null;
            const clone = madoSanitizeSvgForCanvas(svg);

            let width = svg.viewBox?.baseVal?.width || svg.clientWidth || parseFloat(svg.getAttribute('width')) || 800;
            let height = svg.viewBox?.baseVal?.height || svg.clientHeight || parseFloat(svg.getAttribute('height')) || 600;
            width = Math.max(100, Math.ceil(width));
            height = Math.max(100, Math.ceil(height));

            clone.setAttribute('width', width.toString());
            clone.setAttribute('height', height.toString());
            if (!clone.getAttribute('viewBox')) {{
                clone.setAttribute('viewBox', `0 0 ${{width}} ${{height}}`);
            }}

            const serializer = new XMLSerializer();
            let svgString = serializer.serializeToString(clone);
            if (!svgString.includes('xmlns="http://www.w3.org/2000/svg"')) {{
                svgString = svgString.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"');
            }}

            const rawClone = svg.cloneNode(true);
            rawClone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
            rawClone.setAttribute('xmlns:xlink', 'http://www.w3.org/1999/xlink');
            rawClone.setAttribute('width', width.toString());
            rawClone.setAttribute('height', height.toString());
            if (!rawClone.getAttribute('viewBox')) {{
                rawClone.setAttribute('viewBox', `0 0 ${{width}} ${{height}}`);
            }}
            let rawSvgString = serializer.serializeToString(rawClone);

            return {{ svgString: svgString, rawSvgString: rawSvgString, width: width, height: height }};
        }}

        function svgToCanvas(svgData, scale = 2) {{
            return new Promise((resolve, reject) => {{
                const base64Svg = window.btoa(unescape(encodeURIComponent(svgData.svgString)));
                const dataUrl = 'data:image/svg+xml;base64,' + base64Svg;
                const img = new Image();
                img.onload = () => {{
                    const canvas = document.createElement('canvas');
                    canvas.width = svgData.width * scale;
                    canvas.height = svgData.height * scale;
                    const ctx = canvas.getContext('2d');
                    ctx.fillStyle = '#ffffff';
                    ctx.fillRect(0, 0, canvas.width, canvas.height);
                    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
                    resolve(canvas);
                }};
                img.onerror = (err) => {{
                    reject(err);
                }};
                img.src = dataUrl;
            }});
        }}

        // Copy Image to Clipboard
        document.getElementById('btn-copy-img').addEventListener('click', async () => {{
            const svgData = getSvgData();
            if (!svgData) {{
                showToast('다이어그램 SVG 를 찾을 수 없습니다.');
                return;
            }}
            try {{
                const canvas = await svgToCanvas(svgData);
                canvas.toBlob(async (blob) => {{
                    if (blob && navigator.clipboard && window.ClipboardItem) {{
                        await navigator.clipboard.write([new ClipboardItem({{ 'image/png': blob }})]);
                        showToast('클립보드에 PNG 이미지가 복사되었습니다!');
                    }} else {{
                        showToast('이 환경에서는 이미지 복사가 지원되지 않습니다. PNG 저장을 이용하세요.');
                    }}
                }}, 'image/png');
            }} catch (err) {{
                showToast('이미지 복사 실패: ' + err);
            }}
        }});

        // Download PNG
        document.getElementById('btn-download-png').addEventListener('click', async () => {{
            const svgData = getSvgData();
            if (!svgData) {{
                showToast('다이어그램이 그려지지 않아 PNG 로 저장할 수 없습니다.');
                return;
            }}
            try {{
                const canvas = await svgToCanvas(svgData);
                canvas.toBlob((blob) => {{
                    if (!blob) return;
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = {js_filename} + '.png';
                    document.body.appendChild(a);
                    a.click();
                    document.body.removeChild(a);
                    URL.revokeObjectURL(url);
                    showToast('PNG 파일이 다운로드되었습니다.');
                }}, 'image/png');
            }} catch (err) {{
                showToast('PNG 변환 실패: ' + err);
            }}
        }});

        // Download SVG
        document.getElementById('btn-download-svg').addEventListener('click', () => {{
            const svgData = getSvgData();
            if (!svgData) {{
                showToast('다이어그램이 그려지지 않아 SVG 로 저장할 수 없습니다.');
                return;
            }}
            const blob = new Blob([svgData.rawSvgString || svgData.svgString], {{ type: 'image/svg+xml;charset=utf-8' }});
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = {js_filename} + '.svg';
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(url);
            showToast('SVG 파일이 다운로드되었습니다.');
        }});
    </script>
</body>
</html>
"""
    return html_template
