# 미니 프로젝트 2 팀 저장소

## 규칙
- 작업 전에 design.md 를 읽는다. 질문 유형, 도구, 문서 밖 질문 안내, 그래프 구조, 역할은 design.md 에 팀이 정한 대로 만든다
- 모델, 임베딩, 벡터 검색, 그래프는 8~11일차에 쓴 부품(ChatUpstage, UpstageEmbeddings, PGVectorStore, StateGraph, create_agent 등)과 호출 방식으로 만든다. 모델과 임베딩을 HTTP 로 직접 부르지 않는다
- 프롬프트 글은 prompts 폴더의 .md 파일에 두고 코드가 읽는다. .py 안에 프롬프트 글을 적지 않는다
- 근거 표시: PDF 에서 찾은 내용은 [쪽 N], 쪽이 없는 문서(.md, 웹 페이지 등)에서 찾은 내용은 [문단 N], 팀 도구의 결과는 [도구]. 근거가 없으면 지어내지 않고, 문서에서 찾지 못했다는 말과 확인할 곳을 design.md 5번대로 안내한다
- 화면은 Streamlit 으로 만들고, 답 아래에 지난 노드와 호출한 도구를 보여 준다. 앱은 Streamlit Community Cloud 에 배포한다
- 키와 DB 접속 주소는 내 컴퓨터에서는 저장소 맨 위 .env 에서, 배포한 앱에서는 Streamlit Secrets 에서 같은 이름의 환경 변수로 읽는다. 배포한 앱에는 .env 가 없으므로 .env 가 있을 때만 python-dotenv 로 읽는다
- 패키지를 더할 때는 uv add 로 더하고(pip 은 쓰지 않는다) PR 의 바꾼 까닭에 적는다
- 요청받은 파일만 고친다. 다른 팀원이 맡은 파일은 고치지 않는다
- 답, 주석, commit 메시지는 한국어로 쓴다

## 하지 말 것
- .env 를 열거나 고치지 않는다
- API 키, DB 접속 주소, 실명, 연락처를 코드, 프롬프트, README 에 적지 않는다
- .github 폴더는 고치지 않는다
- main 브랜치에 바로 commit 하지 않는다
- 묻지 않고 파일을 지우지 않는다
