# 청년 맞춤 지원정보 Discord 봇 발표 자료

**공개 주소:** [웹 발표 자료 열기](https://sesac-workflow-team2-presentation.vercel.app/)

제공받은 PPTX 원본과 원래 디자인을 유지해 내보낸 슬라이드 이미지 6장을 보관한다. 웹 뷰어는 정적 HTML·CSS·JavaScript로 동작하며 별도 빌드나 API 키가 필요하지 않다.

## 파일

- `청년 맞춤 지원정보 Discord 봇.pptx`: 제공받은 원본 파일
- `slides/01.png`~`slides/06.png`: PowerPoint에서 내보낸 1920×1080 슬라이드
- `slides.json`: 슬라이드의 순서·제목·이미지 경로
- `index.html`, `style.css`, `viewer.js`: 웹 발표 화면
- `vercel.json`: 정적 사이트 배포와 응답 헤더 설정

## 사용 방법

- 이전·다음 버튼, 미리보기, 슬라이드 선택 목록으로 이동한다.
- `←`·`→`, `PageUp`·`PageDown`, 스페이스 키로 이동한다.
- `Home`·`End`는 첫 장·마지막 장으로 이동한다.
- `F` 또는 전체 화면 버튼으로 발표한다. 모바일에서는 화면을 좌우로 밀어 이동할 수도 있다.
- 주소 뒤에 `#slide=3`을 붙이면 3번 슬라이드가 열린다.
- PPTX 원본 다운로드 버튼으로 원본을 내려받는다.

## 로컬 확인

저장소 루트에서 실행한다.

```powershell
uv run python -m http.server 8775 --bind 127.0.0.1 --directory presentation
```

브라우저에서 [로컬 발표 자료](http://127.0.0.1:8775/)를 연다.

## Vercel 배포

해당 Vercel 프로젝트에 배포 권한이 있는 계정으로 로그인한 후 `presentation` 폴더에서 실행한다.

```powershell
cd presentation
npx vercel@69.10.0 deploy --prod --project sesac-workflow-team2-presentation
```

배포 대상은 이 폴더의 발표 자료다. Vercel 연결 정보와 로컬 환경변수 파일은 Git과 업로드 대상에서 제외한다.

원본을 수정하면 PowerPoint에서 PNG를 다시 내보내 `slides`의 같은 순서에 반영하고 `slides.json`의 제목을 확인한다. 장수가 바뀌면 `index.html`의 초기 표시와 설명도 함께 바꾼다. 웹 슬라이드와 원본을 갱신한 뒤 위 명령으로 다시 배포한다.
