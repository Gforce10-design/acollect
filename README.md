# acollect

A polite, browser-free reader for the public web. It reads pages, searches (through your own local SearXNG), crawls one site at a time, follows a few public feeds, and calls 34 public-data providers, from the command line or as a local MCP server. It checks robots.txt for ordinary pages, says who it is, and stops when a site refuses. Messages and most of this document are in Korean.

## 무엇을 하나

| 명령 | MCP 도구 | 하는 일 |
|---|---|---|
| `read` | `read_page` | 쪽 하나를 마크다운으로 바꾼다. HTML, 일반 글, JSON, PDF를 읽는다 |
| `find` | `find_web` | 내 컴퓨터에서 도는 SearXNG에 검색을 맡긴다 |
| `crawl` | `crawl_site` | 한 호스트 안의 링크를 따라가며 쪽마다 읽는다 |
| `feed` | `feed_watch` | 기관 보도자료 피드와 언론사의 공식 Bluesky 계정 글을 시각 순서로 모은다 |
| `data` | `data_discover`, `data_inspect`, `data_run` | 논문·회사·금융·뉴스·SNS·영상 정보 공급자 34개를 부른다 |
| `store` | `store_search` | 내 컴퓨터에 보관한 결과를 낱말로 찾는다 |

`read`는 받은 화면의 글과 내보낸 글을 견주어 상태를 함께 낸다. 「다 읽었다」고 보증하는 상태는 없다.

| 상태 | 뜻 |
|---|---|
| `확인된 차이 없음(…)` | 견주었고 다른 곳을 찾지 못했다 |
| `다른 곳 찾음(…)` | 견주어 다른 곳을 찾았다 |
| `미확인` | 견줄 화면이 없거나(PDF, JSON 등) 견주지 못했다. 글이 적거나 메뉴뿐으로 보일 때도 이렇게 낸다 |
| `일부` | 받은 것이 일부뿐이거나(유료 벽, 접힌 구역, 크기 상한에 잘림), 글이 200자가 안 된다 |
| `차단`, `원천 오류`, `도구 오류`, `결과 없음` | 받지 못했다 |

`read`가 성공했을 때 프로그램에서 가르려면 기계용 칸 `compared`(`difference`, `no_difference`, `not_compared`, `not_applicable`)를 쓴다.

## 하지 않는 것

- 로그인, 유료 벽, 캡차, 동의 화면, 봇 확인을 넘지 않는다.
- 브라우저를 띄우거나 흉내 내지 않는다. 화면을 그려야 나오는 글은 읽지 못한다.
- 영상, 소리, 자막을 찾아 받지 않는다. 그런 파일의 주소를 직접 주면 받은 뒤 형식을 보고 거절하고, 일반 글로 오는 자막 파일은 글로 읽는다.
- 시스템 프록시를 쓰지 않는다.

## 설치

[uv](https://docs.astral.sh/uv/)와 Python 3.11~3.13이 필요하다. macOS에서 시험했다. `fcntl`을 쓰므로 Windows에서는 돌지 않는다.

```sh
git clone https://github.com/Gforce10-design/acollect.git
cd acollect
uv sync --frozen
uv run acollect --help
```

- PDF를 읽으려면 poppler의 `pdftotext`가 있어야 한다.
- `find`를 쓰려면 SearXNG를 `127.0.0.1`에 띄우고, 그 설정의 `search.formats`에 `json`을 넣는다. 나머지 명령에는 필요 없다.

## 명령줄

```sh
uv run acollect read https://example.com/
uv run acollect find "찾을 말" --limit 5
uv run acollect crawl https://example.com/ --max-pages 5
uv run acollect feed --window 1d --sources primary --lines
uv run acollect data discover gleif
uv run acollect data inspect companies.gleif.search
uv run acollect data run companies.gleif.search --options '{"query": "Example", "limit": 2}'
uv run acollect store Example
```

결과는 JSON으로 나온다(`feed --lines`는 한 줄 목록). `read`, `find`, `crawl`, `feed`의 결과는 보관 폴더에 남는다. 남기지 않으려면 명령 앞에 `--no-store`를 둔다.

```sh
uv run acollect --no-store read https://example.com/
```

종료 값: `0` 성공, `3` 정책 거절(금지한 주소, 이름 풀이 실패), `4` 받지 못함, `5` 부품이 없거나 공급자·입력 오류. `argparse`가 거절한 명령은 `2`다. 미리 걸러 내지 못한 잘못된 입력이나 설정(없는 설정 파일, `store`에 준 `example.com` 같은 낱말 따위)은 파이썬 오류를 내고 `1`로 끝난다.

## MCP 연결

로컬 stdio 서버다. MCP 클라이언트의 서버 설정에 이렇게 적고 경로를 바꾼다.

```json
{
  "mcpServers": {
    "acollect": {
      "command": "uv",
      "args": ["run", "--frozen", "--directory", "/path/to/acollect", "acollect-mcp"]
    }
  }
}
```

## 설정

설정 파일 없이도 돈다. 바꿀 칸만 TOML로 적고 `--config 파일` 또는 `ACOLLECT_CONFIG`로 준다.

```toml
[store]
root = "~/acollect-store"

[searxng]
url = "http://127.0.0.1:8888"

[limits]
timeout_seconds = 30
crawl_max_pages = 200

[deny]
hosts = ["private.example.com"]
```

`[deny] hosts`를 적으면 내장 목록(금융 로그인 사이트)을 통째로 바꾼다. 모든 칸은 [`src/acollect/config.py`](src/acollect/config.py)에 있다. 논문 서지 공급자(`research.*`)는 정해진 API에만 나가며 이 목록을 보지 않는다.

| 환경 변수 | 쓰임 |
|---|---|
| `ACOLLECT_CONFIG` | 설정 파일 경로 |
| `ACOLLECT_OA_EMAIL` | Unpaywall이 요구하는 연락 메일. 비우면 예시 주소를 보내므로, 논문 기능을 쓴다면 자기 주소를 넣는다. 넣은 주소는 Unpaywall로 나간다 |
| `ELSEVIER_API_KEY` 또는 `ELSEVIER_API_KEY_FILE` | Elsevier 공식 API 열쇠. 없으면 그 길을 건너뛴다 |
| `COMPANIES_HOUSE_API_KEY` 또는 `COMPANIES_HOUSE_API_KEY_FILE` | 영국 회사 등기의 무료 열쇠. 없으면 그 공급자만 거절한다 |

## 공급자

| 묶음 | 이름 |
|---|---|
| 논문 | `research.openalex.work`, `research.openalex.search`, `research.unpaywall.doi`, `research.crossref.work`, `research.europepmc.search` |
| 회사 | `companies.gleif.search`, `companies.gleif.record`, `companies.sec.lookup`, `companies.fr.search`, `companies.eu.vat`, `companies.uk.search`, `companies.uk.company`, `companies.wikidata.search`, `companies.wikidata.entity`, `companies.wikipedia.summary` |
| 금융 | `finance.sec.company`, `finance.sec.facts`, `finance.sec.document`, `finance.sec.fulltext`, `finance.ecb.series`, `finance.worldbank.indicator`, `finance.dbnomics.series` |
| 뉴스 | `news.hn.search`, `news.hn.stories`, `news.gdelt.search`, `news.feed.read`, `news.feed.official` |
| SNS | `social.bsky.profile`, `social.bsky.posts`, `social.bsky.thread`, `social.mastodon.tag`, `social.mastodon.account`, `social.lemmy.search` |
| 영상 | `video.youtube.info`(제목·채널·날짜·길이·설명 앞부분) |

입력과 출력, 호출 간격, 자료의 이용 조건은 `data inspect 이름`에 나온다. `news.hn.stories`가 글을 하나씩 받을 때의 간격은 적힌 것보다 짧은 0.05초다.

## 지키는 예의

- 이름표(User-Agent)에 `acollect`라고 밝힌다. 연락처는 넣지 않는다. Elsevier와 로컬 SearXNG에는 이름표를 따로 적지 않는다.
- `read`의 일반 쪽, `crawl`, 피드, SEC의 문서와 전문 검색, 유튜브, Mastodon과 Lemmy 서버는 robots.txt를 먼저 확인하고, 막혀 있으면 읽지 않는다. robots.txt가 서버 오류나 통신 실패로 오지 않아도 읽지 않는다. 4xx로 답하면(없음 포함) RFC 9309대로 막은 것이 없다고 본다.
- robots.txt를 확인하지 않는 곳이 있다: 설명서가 있는 공식 API와, DOI로 공개 논문을 찾을 때 OpenAlex·Unpaywall이 알려 준 PDF 주소.
- 401·402·403·407·429로 거절하면 그 요청은 거기서 끝난다. 다른 부품이나 방법으로 다시 묻지 않는다. `crawl`은 쪽이 429로 답하면 바로 멈추고, 그 밖의 거절이나 서버·통신 실패는 세 번 이어지면 멈춘다.
- 공급자(`data run`)는 429, 503, 그리고 `Retry-After`를 달고 온 오류 응답(400 이상)을 저절로 다시 묻지 않는다. 실패 결과의 `http_status`에 상태를, `retry_after`에 받은 `Retry-After`를 풀이하지 않고 온 만큼 모두 남긴다(주소나 열쇠처럼 보이는 글자는 다른 결과와 똑같이 가려진다). 언제 다시 부를지는 부르는 쪽이 정한다.
- 그 밖의 서버 오류와 통신 실패는 세 번까지 묻는다(`news.feed.*`는 한 번만). 본문까지 온전히 온 성공 응답과 옮겨 가기에 달린 `Retry-After`는 보지 않는다. 성공 상태라도 본문이 끊기거나 `Content-Length`와 다르면 실패이고, 그때 `Retry-After`가 있었으면 `retry_after`에 남기고 다시 묻지 않는다. robots.txt를 받다가 실패한 때에는 `http_status`와 `retry_after`가 남지 않는다.
- 유튜브의 영상 쪽과, Europe PMC 검색에 곁들이는 OpenAlex 검색은 실패해도 앞에서 받은 자료를 낸다. 오류로 답했으면 `data`의 `not_received`에 같은 칸을 남긴다. 그 밖의 공급자는 여러 요청 가운데 하나가 실패하면 전체가 실패다. 모회사나 임원 목록이 없다는 404만 빈 칸으로 낸다.
- `crawl`은 한 번에 하나씩, 요청 사이를 1초 이상 띄우고(robots.txt가 다른 주소로 옮겨 가는 요청은 빼고) `Crawl-delay`가 더 길면 그것을 따른다. 로그아웃이나 삭제처럼 부르기만 해도 바뀔 수 있는 주소는 이름으로 가려 열지 않는다. 모두 가려내지는 못한다(예: `/delete-post-12`는 연다).
- 피드와 공식 API 공급자는 로이터, 블룸버그, 야후의 사이트를 열지 않는다. 제목은 공식 Bluesky 계정의 공개 글에서 온다. 그 글의 짧은 링크(reut.rs, bloom.bg, yhoo.it)에는 어디를 가리키는지만 묻는다.
- 내부망 주소로 나가지 않는다. 설정한 로컬 SearXNG만 예외다.

기본으로 꺼진 부품이 둘 있다. `dart_viewer`는 DART 공시 뷰어를 읽는데, 그 사이트의 robots.txt가 막은 경로이고 부품은 robots.txt를 확인하지 않는다. `curl_cffi`는 같은 읽기를 다른 통신 부품으로 한다.

## 약관과 저작권

- 각 사이트의 약관, robots.txt, API 이용 조건을 지킬 책임은 쓰는 사람에게 있다. 이 도구가 읽을 수 있다는 것이 허락받았다는 뜻은 아니다.
- 받은 글과 자료의 권리는 원래 주인에게 있다. 허락 없이 다시 배포하지 않는다.
- 유튜브 약관은 허락 없는 자동 접근을 제한한다. SEC와 위키미디어는 이름표에 연락처를 적으라고 하는데 이 도구는 적지 않으므로 거절될 수 있다.
- 검색어와 입력은 바깥 원천에 그대로 전달된다. 비공개 메모, 계좌, 이름 목록 같은 것을 넣지 않는다. `find`는 검색어에 `OR`이 있거나 결과가 없으면 검색어를 조금 바꿔 찾는다.

## 알려진 한계

- 추출기가 본문의 문단을 고르지 않을 수 있다. 받은 화면에 있었는데 내보낸 글에 없는 문단의 수를 `paragraph_check`에 낸다.
- 보관한 글은 암호화하지 않는다. 지우려면 보관 폴더에서 직접 지운다.
- 비밀값 가리기는 이름과 모양으로 한다. 모든 비밀값을 찾는다는 보증은 없고, 읽은 쪽의 본문은 가리지 않는다. JSON 쪽과 공급자 결과의 글에서는 열쇠처럼 보이는 글자가, 공급자 결과에서는 주소도 가려질 수 있다.
- IPv6를 직접 적은 주소는 읽지 않는다. 이제 쓰지 않는 사이트 로컬 IPv6 대역(`fec0::/10`)은 내부망으로 가려내지 못한다.
- `read`를 부르면 urllib3의 SOCKS 안내(`DependencyWarning`)가 표준 오류에 나올 수 있다. 이 도구는 SOCKS를 쓰지 않으므로 결과와 상관없다.
- 원천이 응답 모양을 바꾸면 그 공급자는 실패하고, 논문 서지 공급자는 실패 대신 빈 값을 낼 수 있다.
- 연결이 도중에 끊겨 짧게 온 쪽이나 robots.txt를 온전한 것으로 볼 수 있다.

## 시험

시험은 가짜 응답과 `127.0.0.1` 서버만 쓴다.

```sh
uv run python -m unittest discover -s tests
```

## 라이선스

[MIT](LICENSE)
