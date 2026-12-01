import csv
import html
import queue
import random
import re
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
from urllib.parse import urlsplit, urlunsplit, parse_qs, urlencode

import requests
from bs4 import BeautifulSoup

# =========================
# 상수
# =========================

APP_VERSION = "v1.2"
APP_AUTHOR = "발망가져"

SITE_ROOT = "https://www.inven.co.kr"
FREE_BOARD_URL = "https://www.inven.co.kr/board/maple/5974"
COMMENT_API = "https://www.inven.co.kr/common/board/comment.json.php"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/154.0.0.0 Safari/537.36"
)

# 게시판 종류 (첫 번째 드롭다운)
BOARD_FREE = "자유게시판"
BOARD_CHU = "10추천 게시판"
BOARD_JOB = "직업게시판"
BOARD_TYPES = [BOARD_FREE, BOARD_CHU, BOARD_JOB]

ALL_JOBS = "전체"

# 직업게시판: 직업군 -> (게시판 번호, 세부 직업 목록)
# 세부 직업 이름은 인벤 직업게시판의 '카테고리' 목록과 글자까지 똑같아야 한다 (2026년 12월 기준).
# 새 직업이 추가되면 해당 직업군 목록에 이름만 추가하면 된다.
JOB_BOARDS = {
    "전사": ("2294", [
        "히어로", "팔라딘", "다크나이트", "소울마스터", "아란", "데몬슬레이어", "미하일",
        "카이저", "데몬어벤져", "제로", "블래스터", "아델", "렌", "핑크빈", "팁/정보", "기타",
    ]),
    "마법사": ("2295", [
        "아크(불독)", "아크(썬콜)", "비숍", "플레임위자드", "에반", "배틀메이지", "루미너스",
        "키네시스", "일리움", "라라", "레테", "팁/정보",
    ]),
    "궁수": ("2296", [
        "보우마스터", "신궁", "윈드브레이커", "와일드헌터", "메르세데스", "패스파인더", "카인",
        "팁/정보", "기타",
    ]),
    "도적": ("2297", [
        "나이트로드", "섀도어", "나이트워커", "듀얼블레이드", "괴도팬텀", "카데나", "호영", "칼리",
        "팁/정보", "기타",
    ]),
    "해적": ("2298", [
        "메카닉", "바이퍼", "캡틴", "스트라이커", "캐논슈터", "엔젤릭버스터", "제논", "은월",
        "아크", "예티", "팁/정보", "기타",
    ]),
}


def build_board(board_type, job_group=None, job=None):
    """드롭다운 선택값으로 (게시판 URL, 파일 이름 등에 쓸 표시 이름)을 만든다."""
    if board_type == BOARD_CHU:
        return FREE_BOARD_URL + "?my=chu", "10추"
    if board_type == BOARD_JOB:
        board_id, _ = JOB_BOARDS[job_group]
        url = f"{SITE_ROOT}/board/maple/{board_id}"
        if job and job != ALL_JOBS:
            return url + "?" + urlencode({"category": job}), f"{job_group}-{job}"
        return url, f"{job_group}-{ALL_JOBS}"
    return FREE_BOARD_URL, "자유게시판"


def default_output_dir():
    """저장 폴더 기본값: exe로 실행하면 exe가 있는 폴더, 파이썬으로 실행하면 이 파일이 있는 폴더."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def safe_filename(text):
    """윈도우 파일 이름에 쓸 수 없는 문자( \\ / : * ? \" < > | )와 공백을 _ 로 바꾼다."""
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", text).strip("_")
    return cleaned or "결과"


def make_output_path(folder, board_label, nickname):
    """예: 전사-블래스터_닉네임_20261201_153000.csv  (실행할 때마다 새 파일)"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return Path(folder) / f"{safe_filename(board_label)}_{safe_filename(nickname)}_{stamp}.csv"


# =========================
# 설정 / 예외
# =========================

@dataclass
class CrawlConfig:
    """크롤링 한 번에 필요한 설정값 묶음 (전역변수 대신 이 객체로 전달한다)."""
    board_url: str
    board_label: str
    nickname: str
    start_page: int
    end_page: int
    delay: float
    output_file: str


class AccessBlockedError(Exception):
    """403/429 등 접근 제한이 걸렸을 때 크롤링을 즉시 멈추기 위한 예외."""


# =========================
# 댓글 데이터 처리 (설정이 필요 없는 순수 함수들)
# =========================

def extract_comments(data):
    comments = []
    if not isinstance(data, dict):
        return comments

    comment_list = data.get("commentlist", [])
    if isinstance(comment_list, dict):
        comment_list = [comment_list]

    if isinstance(comment_list, list):
        for block in comment_list:
            if not isinstance(block, dict):
                continue
            items = block.get("list", [])
            if isinstance(items, list):
                comments.extend(items)

    best = data.get("bestcomment", {})
    if isinstance(best, dict):
        best_items = best.get("list", [])
        if isinstance(best_items, list):
            comments.extend(best_items)

    # 삭제된 댓글 등 dict 형태가 아닌 항목이 섞여 있어도 죽지 않도록 걸러낸다.
    return [c for c in comments if isinstance(c, dict)]


def comment_key(comment):
    attr = comment.get("__attr__", {})
    if isinstance(attr, dict):
        comment_id = attr.get("cmtidx")
        if comment_id:
            return str(comment_id)

    return (
        comment.get("o_name", ""),
        comment.get("o_date", ""),
        comment.get("o_comment", ""),
    )


def find_target_comments(comments, nickname):
    found = []
    for comment in comments:
        comment_nickname = str(comment.get("o_name", "")).strip()
        if comment_nickname != nickname:
            continue

        raw = str(comment.get("o_comment", "") or "")
        decoded = html.unescape(raw)
        soup = BeautifulSoup(decoded, "html.parser")

        content = soup.get_text(" ", strip=True)
        has_media = bool(soup.select("img, video, picture, svg, source"))

        if has_media or not content:
            content = "[이미지/이모티콘]"

        attr = comment.get("__attr__", {})
        if not isinstance(attr, dict):
            attr = {}

        found.append({
            "comment": content,
            "date": comment.get("o_date", ""),
            "comment_id": attr.get("cmtidx", ""),
        })

    return found


# =========================
# 크롤러 (설정과 상태를 객체 안에 보관)
# =========================

class Crawler:
    def __init__(self, config, stop_event, log, status, pause_event=None):
        """
        config:      CrawlConfig
        stop_event:  threading.Event (set 되면 중단)
        log:         log(text)            - 진행 로그 출력용 콜백
        status:      status(text, pct)    - 상태 문구 / 진행률 갱신용 콜백
        pause_event: threading.Event (set 되면 일시정지, clear 되면 재개)
        """
        self.config = config
        self.stop_event = stop_event
        self.pause_event = pause_event
        self.log = log

        # 일시정지 때 "지금 어디까지 했는지"를 다시 보여줄 수 있도록 마지막 상태를 기억해 둔다.
        self._status_cb = status
        self._last_text = ""
        self._last_pct = 0
        self._results = []
        self.status = self._report

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Language": "ko-KR,ko;q=0.9",
        })

        self.board_id = self._parse_board_id(config.board_url)
        self.failed_articles = []   # 댓글을 가져오지 못한 글 ID
        self.failed_pages = []      # 목록을 가져오지 못한 게시판 페이지

        self.output_path = Path(config.output_file)
        self.saved_path = None      # 마지막으로 실제 저장에 성공한 파일
        self._lock_warned = False

    # ---------- 공통 도구 ----------

    @staticmethod
    def _parse_board_id(board_url):
        match = re.search(r"/board/maple/(\d+)", board_url)
        if not match:
            raise ValueError("게시판 주소에서 게시판 번호를 찾을 수 없습니다.")
        return match.group(1)

    def _wait(self):
        delay = self.config.delay
        # sleep 대신 Event.wait 를 써서, 대기 중에 중단을 눌러도 바로 반응한다.
        self.stop_event.wait(random.uniform(max(0.1, delay - 0.1), delay + 0.1))
        self._pause_gate()

    def _report(self, text, pct):
        self._last_text, self._last_pct = text, pct
        self._status_cb(text, pct)

    def _pause_gate(self):
        """일시정지 상태면 재개(또는 중단)될 때까지 여기서 멈춰 있는다. 이미 보낸 요청은 끝까지 받고 멈춘다."""
        if self.pause_event is None or not self.pause_event.is_set() or self.stop_event.is_set():
            return

        self.log("\n[일시정지] 재개를 누르면 이어서 진행합니다.")
        self.save_results(self._results)
        self.log("현재까지의 결과를 저장했습니다.")
        self._status_cb(f"일시정지됨 · {self._last_text}", self._last_pct)

        while self.pause_event.is_set() and not self.stop_event.is_set():
            self.stop_event.wait(0.2)

        if not self.stop_event.is_set():
            self.log("[재개] 이어서 진행합니다.\n")
            self._status_cb(self._last_text, self._last_pct)

    @staticmethod
    def _check_blocked(response):
        if response.status_code in (403, 429):
            raise AccessBlockedError(f"접근 제한 발생: HTTP {response.status_code}")

    def _get_page_url(self, page):
        parts = urlsplit(self.config.board_url)
        params = parse_qs(parts.query, keep_blank_values=True)
        params["p"] = [str(page)]
        query = urlencode(params, doseq=True)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))

    def _get_article_url(self, article_id):
        return f"{SITE_ROOT}/board/maple/{self.board_id}/{article_id}"

    def _mark_failed(self, article_id):
        if article_id not in self.failed_articles:
            self.failed_articles.append(article_id)

    # ---------- 게시글 목록 ----------

    def get_board_posts(self, page):
        url = self._get_page_url(page)
        try:
            response = self.session.get(url, timeout=20)
            self._check_blocked(response)
            response.raise_for_status()
        except requests.RequestException as e:
            self.log(f"\n게시판 요청 실패 (페이지 {page}): {e}")
            self.failed_pages.append(page)
            return []

        soup = BeautifulSoup(response.text, "html.parser")
        posts = {}

        target_table = None
        for table in soup.select("table"):
            text = table.get_text(" ", strip=True)
            if all(word in text for word in ["번호", "제목", "글쓴이", "등록일", "조회", "추천"]):
                target_table = table
                break

        if target_table is None:
            self.log(f"\n페이지 {page}: 게시글 목록 테이블을 찾지 못함")
            self.failed_pages.append(page)
            return []

        pattern = re.compile(rf"/board/maple/{re.escape(self.board_id)}/(\d+)")

        for a in target_table.select("a[href]"):
            href = a.get("href", "")
            match = pattern.search(href)
            if not match:
                continue

            article_id = match.group(1)
            title = a.get_text(" ", strip=True)
            if not title:
                continue

            row = a.find_parent("tr")
            comment_element = row.select_one(".con-comment") if row else None
            comment_count = None

            if comment_element:
                raw_count = comment_element.get("data-opinion-bbs-opi")
                if raw_count is not None:
                    try:
                        comment_count = int(raw_count)
                    except (TypeError, ValueError):
                        pass

            if article_id not in posts:
                posts[article_id] = {
                    "article_id": article_id,
                    "title": title,
                    # 직업게시판 링크에는 ?category=... 가 붙어 있어서 깔끔한 글 주소로 통일한다.
                    "url": self._get_article_url(article_id),
                    "comment_count": comment_count,
                }

        return list(posts.values())

    # ---------- 댓글 ----------

    def request_comments(self, article_id, titles=None):
        data = {
            "comeidx": self.board_id,
            "articlecode": str(article_id),
            "sortorder": "date",
            "act": "list",
            "out": "json",
            "replynick": "",
            "replyidx": "0",
            "uploadurl": "",
            "imageposition": "",
            "videoloading": "lazy",
        }

        if titles is not None:
            data["titles"] = str(titles)

        headers = {
            "Referer": self._get_article_url(article_id),
            "X-Requested-With": "XMLHttpRequest",
        }

        try:
            response = self.session.post(
                COMMENT_API,
                data=data,
                headers=headers,
                timeout=20,
            )
            self._check_blocked(response)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as e:
            self.log(f"\n댓글 요청 실패 (글 {article_id}): {e}")
            return None

    def get_all_comments(self, article_id):
        """(댓글 목록, 정상 수집 여부)를 돌려준다. 요청이 실패하면 정상 수집 여부가 False."""
        first_data = self.request_comments(article_id)
        if first_data is None:
            return [], False

        collected = {}
        for comment in extract_comments(first_data):
            collected[comment_key(comment)] = comment

        try:
            expected_count = int(first_data.get("cmtcount", 0))
        except (TypeError, ValueError, AttributeError):
            expected_count = 0

        complete = True
        offset = 100
        max_extra_requests = 100
        extra_requests = 0

        while (
            expected_count > 0
            and len(collected) < expected_count
            and extra_requests < max_extra_requests
        ):
            if self.stop_event.is_set():
                break
            self._wait()
            data = self.request_comments(article_id, titles=offset)
            if data is None:
                complete = False
                break

            new_count = 0
            for comment in extract_comments(data):
                key = comment_key(comment)
                if key not in collected:
                    collected[key] = comment
                    new_count += 1

            extra_requests += 1
            # 삭제된 댓글이 댓글 수에 포함돼 있으면 expected_count 를 영영 못 채운다.
            # 새 댓글이 더 안 나오면 끝까지 본 것으로 보고 정상 종료한다.
            if new_count == 0:
                break
            offset += 100

        return list(collected.values()), complete

    def _search_article(self, article_id):
        """글 하나에서 대상 닉네임 댓글을 찾는다. 실패해도 예외를 밖으로 내보내지 않고 기록만 남긴다."""
        try:
            comments, complete = self.get_all_comments(article_id)
            if not complete:
                self._mark_failed(article_id)
            return find_target_comments(comments, self.config.nickname)
        except AccessBlockedError:
            raise
        except Exception as exc:
            self._mark_failed(article_id)
            self.log(f"\n글 {article_id} 처리 중 오류: {exc}")
            return []

    # ---------- 저장 ----------

    @staticmethod
    def _write_csv(path, results):
        fieldnames = [
            "title",
            "comment",
            "url",
            "nickname",
            "article_id",
            "date",
            "comment_id",
        ]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(results)

    def save_results(self, results):
        """
        CSV를 저장한다. 엑셀이 파일을 열고 있으면 윈도우가 쓰기를 막는데(PermissionError),
        이때는 같은 폴더의 *_backup.csv 에 대신 저장해서 결과를 잃지 않게 한다.
        엑셀을 닫으면 다음 저장부터 원래 파일에 다시 저장된다.
        """
        try:
            self._write_csv(self.output_path, results)
            self.saved_path = self.output_path
            return
        except OSError as exc:
            primary_error = exc

        backup = self.output_path.with_name(self.output_path.stem + "_backup" + self.output_path.suffix)
        try:
            self._write_csv(backup, results)
            self.saved_path = backup
            if not self._lock_warned:
                self._lock_warned = True
                self.log(
                    "\n[경고] CSV 파일이 엑셀 등 다른 프로그램에서 열려 있어 저장하지 못했습니다. "
                    f"대신 백업 파일에 저장합니다: {backup.name}"
                )
        except OSError as exc:
            self.log(f"\n[경고] CSV 저장 실패: {primary_error} / 백업 저장도 실패: {exc}")

    def save_failures(self):
        if self.failed_pages:
            pages = ", ".join(str(p) for p in self.failed_pages)
            self.log(f"\n[실패] 게시판 페이지 {len(self.failed_pages)}개: {pages}")

        if not self.failed_articles:
            return

        ids = ", ".join(self.failed_articles)
        self.log(f"\n[실패] 댓글을 가져오지 못한 글 {len(self.failed_articles)}개: {ids}")

        failed_path = self.output_path.with_name(self.output_path.stem + "_failed_ids.txt")
        try:
            failed_path.write_text("\n".join(self.failed_articles) + "\n", encoding="utf-8")
            self.log(f"실패한 글 ID 저장 위치: {failed_path}")
        except OSError as exc:
            self.log(f"[경고] 실패 글 ID 저장 실패: {exc}")

    # ---------- 실행 ----------

    def run(self):
        cfg = self.config
        all_posts = {}
        results = []
        self._results = results
        stopped = False

        try:
            self.log(f"대상 게시판: {cfg.board_label}")
            self.log(f"저장 파일: {self.output_path.name}")
            self.log("게시글 수집 시작...")
            total_pages = cfg.end_page - cfg.start_page + 1

            for page in range(cfg.start_page, cfg.end_page + 1):
                self._pause_gate()
                if self.stop_event.is_set():
                    stopped = True
                    self.log("\n[알림] 사용자에 의해 크롤링이 중단되었습니다.")
                    break

                posts = self.get_board_posts(page)
                for post in posts:
                    all_posts[post["article_id"]] = post

                curr_p = page - cfg.start_page + 1
                # 게시글 수집은 전체 과정 중 30% 비중으로 계산
                progress_pct = int((curr_p / total_pages) * 30)
                self.status(f"게시글 수집 중 ({curr_p}/{total_pages}페이지)", progress_pct)
                self.log(f"[{progress_pct}%] 게시글 수집 중: {curr_p}/{total_pages}페이지 (누적 {len(all_posts)}개)")

                if page < cfg.end_page:
                    self._wait()

            if not stopped:
                total = len(all_posts)
                self.log(f"게시글 수집 완료: 총 {total}개")

                api_posts = [p for p in all_posts.values() if p["comment_count"] != 0]
                api_total = len(api_posts)
                skipped_count = total - api_total

                self.log(f"댓글 검색 대상: {api_total}개 (댓글 0개 제외: {skipped_count}개)")
                self.log("댓글 검색 시작...")

                for index, post in enumerate(api_posts, start=1):
                    self._pause_gate()
                    if self.stop_event.is_set():
                        stopped = True
                        self.log("\n[알림] 사용자에 의해 크롤링이 중단되었습니다.")
                        break

                    article_id = post["article_id"]
                    title = post["title"]
                    short_title = title if len(title) <= 30 else title[:30] + "…"
                    self.log(f"[{index}/{api_total}] {short_title}")

                    matched = self._search_article(article_id)

                    for comment in matched:
                        results.append({
                            "title": post["title"],
                            "comment": comment["comment"],
                            "url": post["url"],
                            "nickname": cfg.nickname,
                            "article_id": article_id,
                            "date": comment["date"],
                            "comment_id": comment["comment_id"],
                        })

                        self.log(f"\n[발견] {post['title']}")
                        self.log(f"댓글: {comment['comment']}")
                        self.log(f"링크: {post['url']}")
                        self.log("-" * 40)

                    # 댓글 검색은 전체 과정 중 30%~100% 범위
                    progress_pct = 30 + int((index / api_total) * 70) if api_total > 0 else 100
                    self.status(f"댓글 검색 중 ({index}/{api_total}개)", progress_pct)

                    if index % 20 == 0:
                        self.save_results(results)

                    if index < api_total:
                        self._wait()

        except AccessBlockedError as e:
            stopped = True
            self.log(f"\n검색 중단: {e}")
        finally:
            self.save_results(results)
            self.save_failures()

        if stopped:
            self.status("중단됨", 0)
        else:
            fail_note = f" (실패 {len(self.failed_articles)}개)" if self.failed_articles else ""
            self.status(f"작업 완료{fail_note}", 100)
            self.log("\n댓글 검색이 완료되었습니다.")

        self.log(f"총 수집 게시글: {len(all_posts)}개 | 발견된 댓글: {len(results)}개")
        self.log(f"저장 위치: {self.saved_path if self.saved_path else '저장 실패'}")
        return results


# =========================
# GUI (tkinter)
# =========================

class MapleCommentFinderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("메이플 댓글 검색기")
        self.root.geometry("450x800")
        self.root.configure(bg="#f8f9fa")

        # 워커 스레드 -> 화면으로 전달되는 이벤트 큐 (("log", 글) / ("status", 글, %) / ("done",))
        self.events = queue.Queue()
        self.stop_event = None
        self.pause_event = None
        self.running = False

        # CSV 저장 폴더 (파일 이름은 시작할 때 자동으로 만든다)
        self.output_dir = tk.StringVar(value=str(default_output_dir()))
        self.output_dir_text = tk.StringVar(value=f"저장 폴더: {self.output_dir.get()}")

        # 스타일 설정
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#f8f9fa")
        style.configure("Card.TFrame", background="#ffffff", relief="flat")
        style.configure("TLabel", background="#f8f9fa", foreground="#333333", font=("맑은 고딕", 9))
        style.configure("Card.TLabel", background="#ffffff", foreground="#666666", font=("맑은 고딕", 9))
        style.configure("Header.TLabel", background="#f8f9fa", foreground="#111111", font=("맑은 고딕", 14, "bold"))
        style.configure("Credit.TLabel", background="#f8f9fa", foreground="#888888", font=("맑은 고딕", 9))
        style.configure("Author.TLabel", background="#f8f9fa", foreground="#007bff", font=("맑은 고딕", 12, "bold"))
        style.configure("SubHeader.TLabel", background="#ffffff", foreground="#333333", font=("맑은 고딕", 10, "bold"))
        style.configure("Small.TLabel", background="#f8f9fa", foreground="#888888", font=("맑은 고딕", 8))

        # 버튼 스타일
        style.configure("Main.TButton", font=("맑은 고딕", 10, "bold"), background="#007bff", foreground="#ffffff")
        style.map("Main.TButton", background=[("active", "#0056b3")])

        style.configure("Pause.TButton", font=("맑은 고딕", 10, "bold"), background="#6c757d", foreground="#ffffff")
        style.map("Pause.TButton", background=[("active", "#545b62")])

        style.configure("Stop.TButton", font=("맑은 고딕", 10, "bold"), background="#dc3545", foreground="#ffffff")
        style.map("Stop.TButton", background=[("active", "#a71d2a")])

        style.configure("Csv.TButton", font=("맑은 고딕", 9), background="#ffffff", foreground="#495057")

        # 메인 컨테이너
        main_frame = ttk.Frame(root, padding=20)
        main_frame.pack(fill="both", expand=True)

        # 타이틀 + 제작자
        header = ttk.Frame(main_frame)
        header.pack(fill="x", pady=(0, 15))
        ttk.Label(header, text="메이플 댓글 검색기", style="Header.TLabel").pack(side="left")
        ttk.Label(header, text="by", style="Credit.TLabel").pack(side="left", anchor="s", padx=(10, 3), pady=(0, 3))
        ttk.Label(header, text=APP_AUTHOR, style="Author.TLabel").pack(side="left", anchor="s", pady=(0, 1))

        # 입력 변수들
        self.board_type_var = tk.StringVar(value=BOARD_FREE)
        self.job_group_var = tk.StringVar(value=next(iter(JOB_BOARDS)))
        self.job_var = tk.StringVar(value=ALL_JOBS)
        self.nickname_var = tk.StringVar(value="")
        self.start_var = tk.StringVar(value="1")
        self.end_var = tk.StringVar(value="10")
        self.delay_var = tk.StringVar(value="1.0")

        # 게시판 선택 (1단계: 게시판 종류)
        ttk.Label(main_frame, text="게시판 선택").pack(anchor="w")
        self.board_combobox = ttk.Combobox(
            main_frame,
            textvariable=self.board_type_var,
            values=BOARD_TYPES,
            state="readonly",
            font=("맑은 고딕", 9),
        )
        self.board_combobox.pack(fill="x", pady=(3, 12))
        self.board_combobox.bind("<<ComboboxSelected>>", self._on_board_type_changed)

        # 게시판 선택 (2단계: 직업게시판일 때만 보이는 직업군 / 세부 직업)
        # 평소에는 pack 하지 않고, 직업게시판을 고르면 게시판 선택 바로 아래에 끼워 넣는다.
        # (빈 프레임을 미리 깔아 두면 숨긴 뒤에도 그 크기만큼 빈 공간이 남는다.)
        self.job_row = ttk.Frame(main_frame)
        self.job_row.columnconfigure(0, weight=1)
        self.job_row.columnconfigure(1, weight=1)

        f_group = ttk.Frame(self.job_row)
        f_group.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        ttk.Label(f_group, text="직업군").pack(anchor="w")
        group_combobox = ttk.Combobox(
            f_group,
            textvariable=self.job_group_var,
            values=list(JOB_BOARDS),
            state="readonly",
            font=("맑은 고딕", 9),
        )
        group_combobox.pack(fill="x", pady=(3, 0))
        group_combobox.bind("<<ComboboxSelected>>", self._on_job_group_changed)

        f_job = ttk.Frame(self.job_row)
        f_job.grid(row=0, column=1, sticky="ew", padx=(5, 0))
        ttk.Label(f_job, text="세부 직업").pack(anchor="w")
        self.job_combobox = ttk.Combobox(
            f_job,
            textvariable=self.job_var,
            state="readonly",
            height=20,
            font=("맑은 고딕", 9),
        )
        self.job_combobox.pack(fill="x", pady=(3, 0))
        self._refresh_job_list()

        # 검색할 닉네임
        ttk.Label(main_frame, text="검색할 닉네임").pack(anchor="w")
        entry_nick = ttk.Entry(main_frame, textvariable=self.nickname_var, font=("맑은 고딕", 9))
        entry_nick.pack(fill="x", pady=(3, 12))

        # 페이지 범위 (시작 / 끝)
        page_frame = ttk.Frame(main_frame)
        page_frame.pack(fill="x", pady=(0, 12))
        page_frame.columnconfigure(0, weight=1)
        page_frame.columnconfigure(1, weight=1)

        f_start = ttk.Frame(page_frame)
        f_start.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        ttk.Label(f_start, text="시작 페이지").pack(anchor="w")
        ttk.Entry(f_start, textvariable=self.start_var, font=("맑은 고딕", 9)).pack(fill="x", pady=(3, 0))

        f_end = ttk.Frame(page_frame)
        f_end.grid(row=0, column=1, sticky="ew", padx=(5, 0))
        ttk.Label(f_end, text="끝 페이지").pack(anchor="w")
        ttk.Entry(f_end, textvariable=self.end_var, font=("맑은 고딕", 9)).pack(fill="x", pady=(3, 0))

        # 요청 간격 (초)
        ttk.Label(main_frame, text="요청 간격 (초)").pack(anchor="w")
        entry_delay = ttk.Entry(main_frame, textvariable=self.delay_var, font=("맑은 고딕", 9))
        entry_delay.pack(fill="x", pady=(3, 15))

        # 크롤링 시작 / 중단 버튼
        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(fill="x", pady=(0, 15))
        for col in range(3):
            btn_frame.columnconfigure(col, weight=1, uniform="buttons")

        self.start_button = ttk.Button(btn_frame, text="크롤링 시작", style="Main.TButton", command=self.start_search)
        self.start_button.grid(row=0, column=0, sticky="ew", padx=(0, 4), ipady=5)

        self.pause_button = ttk.Button(btn_frame, text="일시정지", style="Pause.TButton", command=self.toggle_pause, state="disabled")
        self.pause_button.grid(row=0, column=1, sticky="ew", padx=4, ipady=5)

        self.stop_button = ttk.Button(btn_frame, text="크롤링 중단", style="Stop.TButton", command=self.stop_search, state="disabled")
        self.stop_button.grid(row=0, column=2, sticky="ew", padx=(4, 0), ipady=5)

        # 하단 고정 영역: 진행 카드보다 먼저 side="bottom"으로 배치해야
        # 창이 낮아도 잘리지 않는다. (먼저 넣은 것이 가장 아래에 놓인다)
        ttk.Label(main_frame, text=f"프로그램 버전 {APP_VERSION}", font=("맑은 고딕", 8), foreground="#888888").pack(side="bottom")

        ttk.Label(main_frame, textvariable=self.output_dir_text, style="Small.TLabel", wraplength=400).pack(side="bottom", anchor="w", pady=(0, 6))

        csv_btn = ttk.Button(main_frame, text="📁  CSV 저장 폴더 선택", style="Csv.TButton", command=self.choose_output)
        csv_btn.pack(side="bottom", fill="x", ipady=4, pady=(0, 4))

        # 진행 상황 카드 & 프로그레스 바 & 로그
        card_frame = ttk.Frame(main_frame, style="Card.TFrame", padding=12)
        card_frame.pack(fill="both", expand=True, pady=(0, 12))

        ttk.Label(card_frame, text="진행 상황", style="SubHeader.TLabel").pack(anchor="w", pady=(0, 4))

        self.status_var = tk.StringVar(value="대기 중 [0%]")
        ttk.Label(card_frame, textvariable=self.status_var, style="Card.TLabel").pack(anchor="w", pady=(0, 6))

        self.progress_bar = ttk.Progressbar(card_frame, length=100, mode="determinate")
        self.progress_bar.pack(fill="x", pady=(0, 10))

        self.log_text = tk.Text(card_frame, height=8, bg="#ffffff", fg="#666666", bd=0, highlightthickness=0, font=("맑은 고딕", 9), wrap="word")
        self.log_text.pack(fill="both", expand=True)
        self.log_text.insert("1.0", "검색 결과가 여기에 표시됩니다.")
        self.log_text.configure(state="disabled")

        # 이벤트 큐 확인은 프로그램이 켜져 있는 동안 계속 돈다 (시작 버튼과 무관).
        self.root.after(100, self.poll_events)

    # ---------- 게시판 선택 ----------

    def _on_board_type_changed(self, _event=None):
        if self.board_type_var.get() == BOARD_JOB:
            self.job_row.pack(fill="x", pady=(0, 12), after=self.board_combobox)
        else:
            self.job_row.pack_forget()

    def _on_job_group_changed(self, _event=None):
        self._refresh_job_list()

    def _refresh_job_list(self):
        _, jobs = JOB_BOARDS[self.job_group_var.get()]
        self.job_combobox.configure(values=[ALL_JOBS] + jobs)
        self.job_var.set(ALL_JOBS)

    def selected_board(self):
        """현재 선택된 (게시판 URL, 표시 이름)."""
        return build_board(self.board_type_var.get(), self.job_group_var.get(), self.job_var.get())

    # ---------- 저장 폴더 ----------

    def choose_output(self):
        folder = filedialog.askdirectory(
            title="CSV 저장 폴더 선택",
            initialdir=self.output_dir.get(),
            mustexist=True,
        )
        if folder:
            self.output_dir.set(folder)
            self.output_dir_text.set(f"저장 폴더: {folder}")

    # ---------- 로그 / 상태 ----------

    def append_log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def set_status(self, text, pct):
        self.status_var.set(f"{text} [{pct}%]")
        self.progress_bar["value"] = pct

    def poll_events(self):
        """워커 스레드가 큐에 넣은 로그/상태를 메인 스레드에서만 화면에 반영한다."""
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break

            kind = event[0]
            if kind == "log":
                self.append_log(event[1])
            elif kind == "status":
                self.set_status(event[1], event[2])
            elif kind == "done":
                self.finish_search()

        self.root.after(100, self.poll_events)

    # ---------- 시작 / 중단 ----------

    def start_search(self):
        if self.running:
            return

        target_nick = self.nickname_var.get().strip()
        if not target_nick:
            messagebox.showerror("입력 오류", "검색할 닉네임을 입력해주세요.")
            return

        try:
            start = int(self.start_var.get())
            end = int(self.end_var.get())
            delay = float(self.delay_var.get())

            if start < 1 or end < start:
                raise ValueError("페이지 범위를 올바르게 설정하세요.")
            if delay < 0.1:
                raise ValueError("요청 간격은 0.1초 이상이어야 합니다.")

        except Exception as exc:
            messagebox.showerror("입력 오류", str(exc))
            return

        folder = Path(self.output_dir.get())
        if not folder.is_dir():
            messagebox.showerror("저장 폴더 오류", f"저장 폴더를 찾을 수 없습니다.\n{folder}\n\n'CSV 저장 폴더 선택'으로 다시 지정해주세요.")
            return

        board_url, board_label = self.selected_board()
        config = CrawlConfig(
            board_url=board_url,
            board_label=board_label,
            nickname=target_nick,
            start_page=start,
            end_page=end,
            delay=delay,
            output_file=str(make_output_path(folder, board_label, target_nick)),
        )

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.running = True
        self.start_button.configure(state="disabled")
        self.pause_button.configure(state="normal", text="일시정지")
        self.stop_button.configure(state="normal")
        self.set_status("크롤링 시작 중...", 0)
        self.clear_log()

        events = self.events
        stop_event = self.stop_event
        pause_event = self.pause_event

        def worker():
            try:
                crawler = Crawler(
                    config,
                    stop_event,
                    log=lambda text: events.put(("log", text + "\n")),
                    status=lambda text, pct: events.put(("status", text, pct)),
                    pause_event=pause_event,
                )
                crawler.run()
            except Exception as exc:
                events.put(("log", f"\n오류 발생: {exc}\n"))
            finally:
                events.put(("done",))

        threading.Thread(target=worker, daemon=True).start()

    def toggle_pause(self):
        if not self.running or self.pause_event is None:
            return

        if self.pause_event.is_set():
            self.pause_event.clear()
            self.pause_button.configure(text="일시정지")
        else:
            self.pause_event.set()
            self.pause_button.configure(text="재개")
            self.status_var.set("일시정지 요청 중...")

    def stop_search(self):
        if self.running and self.stop_event is not None:
            self.stop_event.set()
            self.status_var.set("중단 요청 중...")
            self.pause_button.configure(state="disabled")
            self.stop_button.configure(state="disabled")

    def finish_search(self):
        self.running = False
        self.start_button.configure(state="normal")
        self.pause_button.configure(state="disabled", text="일시정지")
        self.stop_button.configure(state="disabled")


def launch_gui():
    root = tk.Tk()
    MapleCommentFinderApp(root)
    root.mainloop()


if __name__ == "__main__":
    launch_gui()
