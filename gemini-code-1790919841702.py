import requests
import csv
import re
import time
import html
import random
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import threading
import queue
import contextlib
from pathlib import Path
from bs4 import BeautifulSoup
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qs, urlencode

# =========================
# 글로벌 설정 및 크롤링 백엔드
# =========================

BOARD_URL = "https://www.inven.co.kr/board/maple/5974?my=chuchu"
COMMENT_API = "https://www.inven.co.kr/common/board/comment.json.php"

TARGET_NICKNAME = "엣지러너"

START_PAGE = 1
END_PAGE = 10

DELAY_BASE = 1.0

OUTPUT_FILE = "inven_comment_results.csv"

session = requests.Session()
session.headers.update({
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/154.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
})

def get_board_id():
    match = re.search(r"/board/maple/(\d+)", BOARD_URL)
    if not match:
        raise ValueError("BOARD_URL에서 게시판 번호를 찾을 수 없습니다.")
    return match.group(1)

def wait_between_requests():
    # 설정한 DELAY_BASE 기준 +- 0.1초 난수 지연
    min_d = max(0.1, DELAY_BASE - 0.1)
    max_d = DELAY_BASE + 0.1
    time.sleep(random.uniform(min_d, max_d))

def get_page_url(page):
    parts = urlsplit(BOARD_URL)
    params = parse_qs(parts.query, keep_blank_values=True)
    params["p"] = [str(page)]
    query = urlencode(params, doseq=True)
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        parts.path,
        query,
        parts.fragment,
    ))

def get_article_referer(article_id):
    parts = urlsplit(BOARD_URL)
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        f"{parts.path.rstrip('/')}/{article_id}",
        "",
        "",
    ))

def get_board_posts(page):
    url = get_page_url(page)
    try:
        response = session.get(url, timeout=20)
        if response.status_code in (403, 429):
            raise RuntimeError(f"접근 제한 발생: HTTP {response.status_code}")
        response.raise_for_status()
    except RuntimeError:
        raise
    except requests.RequestException as e:
        print(f"\n게시판 요청 실패 (페이지 {page}): {e}")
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
        print(f"\n페이지 {page}: 게시글 목록 테이블을 찾지 못함")
        return []

    board_id = get_board_id()
    pattern = re.compile(rf"/board/maple/{re.escape(board_id)}/(\d+)")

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

        full_url = urljoin("https://www.inven.co.kr", href)

        if article_id not in posts:
            posts[article_id] = {
                "article_id": article_id,
                "title": title,
                "url": full_url,
                "comment_count": comment_count,
            }

    return list(posts.values())

def request_comments(article_id, titles=None):
    board_id = get_board_id()
    data = {
        "comeidx": board_id,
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
        "Referer": get_article_referer(article_id),
        "X-Requested-With": "XMLHttpRequest",
    }

    try:
        response = session.post(
            COMMENT_API,
            data=data,
            headers=headers,
            timeout=20,
        )
        if response.status_code in (403, 429):
            raise RuntimeError(f"접근 제한 발생: HTTP {response.status_code}")
        response.raise_for_status()
        return response.json()
    except RuntimeError:
        raise
    except (requests.RequestException, ValueError) as e:
        print(f"\n댓글 요청 실패 (글 {article_id}): {e}")
        return None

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

    return comments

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

def get_all_comments(article_id):
    first_data = request_comments(article_id)
    if first_data is None:
        return []

    collected = {}
    for comment in extract_comments(first_data):
        collected[comment_key(comment)] = comment

    try:
        expected_count = int(first_data.get("cmtcount", 0))
    except (TypeError, ValueError):
        expected_count = 0

    offset = 100
    max_extra_requests = 100
    extra_requests = 0

    while (
        expected_count > 0
        and len(collected) < expected_count
        and extra_requests < max_extra_requests
    ):
        wait_between_requests()
        data = request_comments(article_id, titles=offset)
        if data is None:
            break

        new_count = 0
        for comment in extract_comments(data):
            key = comment_key(comment)
            if key not in collected:
                collected[key] = comment
                new_count += 1

        extra_requests += 1
        if new_count == 0:
            break
        offset += 100

    return list(collected.values())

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

def save_results(results):
    fieldnames = [
        "title",
        "comment",
        "url",
        "nickname",
        "article_id",
        "date",
        "comment_id",
    ]
    with open(OUTPUT_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)

def main():
    all_posts = {}
    results = []
    stopped = False

    try:
        print("게시글 수집 시작...")
        total_pages = END_PAGE - START_PAGE + 1

        for page in range(START_PAGE, END_PAGE + 1):
            posts = get_board_posts(page)
            for post in posts:
                all_posts[post["article_id"]] = post

            print(f"게시글 수집 중: {page - START_PAGE + 1}/{total_pages}페이지 (누적 {len(all_posts)}개)")

            if page < END_PAGE:
                wait_between_requests()

        total = len(all_posts)
        print(f"게시글 수집 완료: 총 {total}개")

        post_list = list(all_posts.values())
        api_posts = [post for post in post_list if post["comment_count"] != 0]

        api_total = len(api_posts)
        skipped_count = total - api_total

        print(f"댓글 검색 대상: {api_total}개 (댓글 0개 제외: {skipped_count}개)")
        print("댓글 검색 시작...")

        for index, post in enumerate(api_posts, start=1):
            article_id = post["article_id"]
            comments = get_all_comments(article_id)
            matched = find_target_comments(comments, TARGET_NICKNAME)

            for comment in matched:
                result = {
                    "title": post["title"],
                    "comment": comment["comment"],
                    "url": post["url"],
                    "nickname": TARGET_NICKNAME,
                    "article_id": article_id,
                    "date": comment["date"],
                    "comment_id": comment["comment_id"],
                }
                results.append(result)

                print(f"\n[발견] {post['title']}")
                print(f"댓글: {comment['comment']}")
                print(f"링크: {post['url']}")
                print("-" * 40)

            if index % 20 == 0:
                save_results(results)

            if index < api_total:
                wait_between_requests()

    except RuntimeError as e:
        stopped = True
        print(f"\n검색 중단: {e}")
    finally:
        save_results(results)

    if not stopped:
        print("\n댓글 검색이 완료되었습니다.")

    print(f"총 수집 게시글: {len(all_posts)}개 | 발견된 댓글: {len(results)}개")
    print(f"저장 위치: {OUTPUT_FILE}")
    return results


# =========================
# GUI 클래스 (이미지 레이아웃 동일)
# =========================

class QueueWriter:
    def __init__(self, output_queue):
        self.output_queue = output_queue

    def write(self, text):
        if text:
            self.output_queue.put(text)

    def flush(self):
        pass

class MapleCommentFinderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("메이플 댓글 검색기")
        self.root.geometry("450 x 680")
        self.root.configure(bg="#f8f9fa")

        self.log_queue = queue.Queue()
        self.running = False
        self.output_path = tk.StringVar(value=str(Path.cwd() / "inven_comment_results.csv"))

        # 스타일 설정
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#f8f9fa")
        style.configure("Card.TFrame", background="#ffffff", relief="flat")
        style.configure("TLabel", background="#f8f9fa", foreground="#333333", font=("맑은 고딕", 9))
        style.configure("Card.TLabel", background="#ffffff", foreground="#666666", font=("맑은 고딕", 9))
        style.configure("Header.TLabel", background="#f8f9fa", foreground="#111111", font=("맑은 고딕", 14, "bold"))
        style.configure("SubHeader.TLabel", background="#ffffff", foreground="#333333", font=("맑은 고딕", 10, "bold"))
        
        # 버튼 스타일
        style.configure("Main.TButton", font=("맑은 고딕", 10, "bold"), background="#e9ecef", foreground="#495057")
        style.map("Main.TButton", background=[("active", "#dee2e6")])
        style.configure("Csv.TButton", font=("맑은 고딕", 9), background="#ffffff", foreground="#495057")

        # 메인 컨테이너
        main_frame = ttk.Frame(root, padding=20)
        main_frame.pack(fill="both", expand=True)

        # 타이틀
        ttk.Label(main_frame, text="메이플 댓글 검색기", style="Header.TLabel").pack(anchor="w", pady=(0, 15))

        # 입력 변수들
        self.board_var = tk.StringVar(value="https://www.inven.co.kr/board/maple/5974?my=chuchu")
        self.nickname_var = tk.StringVar(value="엣지러너")
        self.start_var = tk.StringVar(value="1")
        self.end_var = tk.StringVar(value="10")
        self.delay_var = tk.StringVar(value="1.0")

        # 1. 게시판 URL
        ttk.Label(main_frame, text="게시판 URL").pack(anchor="w")
        entry_url = ttk.Entry(main_frame, textvariable=self.board_var, font=("맑은 고딕", 9))
        entry_url.pack(fill="x", pady=(3, 12))

        # 2. 검색할 닉네임
        ttk.Label(main_frame, text="검색할 닉네임").pack(anchor="w")
        entry_nick = ttk.Entry(main_frame, textvariable=self.nickname_var, font=("맑은 고딕", 9))
        entry_nick.pack(fill="x", pady=(3, 12))

        # 3. 페이지 범위 (시작 / 끝)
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

        # 4. 요청 간격 (초)
        ttk.Label(main_frame, text="요청 간격 (초)").pack(anchor="w")
        entry_delay = ttk.Entry(main_frame, textvariable=self.delay_var, font=("맑은 고딕", 9))
        entry_delay.pack(fill="x", pady=(3, 15))

        # 5. 크롤링 시작 버튼
        self.start_button = ttk.Button(main_frame, text="크롤링 시작", style="Main.TButton", command=self.start_search)
        self.start_button.pack(fill="x", ipady=6, pady=(0, 15))

        # 6. 진행 상황 & 결과 출력 카드 (통합 카드)
        card_frame = ttk.Frame(main_frame, style="Card.TFrame", padding=12)
        card_frame.pack(fill="both", expand=True, pady=(0, 12))

        ttk.Label(card_frame, text="진행 상황", style="SubHeader.TLabel").pack(anchor="w", pady=(0, 6))
        
        self.status_var = tk.StringVar(value="대기 중")
        ttk.Label(card_frame, textvariable=self.status_var, style="Card.TLabel").pack(anchor="w", pady=(0, 10))

        # 로그 텍스트 영역 (결과 출력창)
        self.log_text = tk.Text(card_frame, bg="#ffffff", fg="#666666", bd=0, highlightthickness=0, font=("맑은 고딕", 9), wrap="word")
        self.log_text.pack(fill="both", expand=True)
        self.log_text.insert("1.0", "검색 결과가 여기에 표시됩니다.")
        self.log_text.configure(state="disabled")

        # 7. CSV 저장 위치 선택 버튼
        csv_btn = ttk.Button(main_frame, text="📁  CSV 저장 위치 선택", style="Csv.TButton", command=self.choose_output)
        csv_btn.pack(fill="x", ipady=4, pady=(0, 8))

        # 8. 하단 상태 문구
        ttk.Label(main_frame, text="화면 예시 · 실제 동작 연결 완료", font=("맑은 고딕", 8), foreground="#888888").pack()

        self.root.after(100, self.poll_log)

    def choose_output(self):
        path = filedialog.asksaveasfilename(
            title="CSV 저장 위치 선택",
            defaultextension=".csv",
            filetypes=[("CSV 파일", "*.csv"), ("모든 파일", "*.*")]
        )
        if path:
            self.output_path.set(path)

    def append_log(self, text):
        self.log_text.configure(state="normal")
        # 최초 안내문구 삭제
        if "검색 결과가 여기에 표시됩니다." in self.log_text.get("1.0", "end"):
            self.log_text.delete("1.0", "end")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def poll_log(self):
        while True:
            try:
                text = self.log_queue.get_nowait()
            except queue.Empty:
                break
            self.append_log(text)
            if "완료" in text or "중단" in text:
                self.status_var.set("완료" if "완료" in text else "중단됨")

        if self.running:
            self.root.after(100, self.poll_log)
        else:
            if not self.log_queue.empty():
                self.root.after(100, self.poll_log)

    def start_search(self):
        global BOARD_URL, TARGET_NICKNAME, START_PAGE, END_PAGE, DELAY_BASE, OUTPUT_FILE

        if self.running:
            return

        try:
            start = int(self.start_var.get())
            end = int(self.end_var.get())
            delay = float(self.delay_var.get())

            if start < 1 or end < start:
                raise ValueError("페이지 범위를 확인하세요.")
            if delay < 0.1:
                raise ValueError("요청 간격은 0.1초 이상이어야 합니다.")
            if not self.board_var.get().strip():
                raise ValueError("게시판 URL을 입력하세요.")
            if not self.nickname_var.get().strip():
                raise ValueError("닉네임을 입력하세요.")

            BOARD_URL = self.board_var.get().strip()
            get_board_id()  # 검증

        except Exception as exc:
            messagebox.showerror("입력 오류", str(exc))
            return

        TARGET_NICKNAME = self.nickname_var.get().strip()
        START_PAGE, END_PAGE = start, end
        DELAY_BASE = delay
        OUTPUT_FILE = self.output_path.get().strip()

        self.running = True
        self.start_button.configure(state="disabled")
        self.status_var.set("크롤링 진행 중...")
        
        # 텍스트 초기화
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

        def worker():
            try:
                with contextlib.redirect_stdout(QueueWriter(self.log_queue)):
                    main()
            except Exception as exc:
                self.log_queue.put(f"\n오류 발생: {exc}\n")
            finally:
                self.root.after(0, self.finish_search)

        threading.Thread(target=worker, daemon=True).start()

    def finish_search(self):
        self.running = False
        self.start_button.configure(state="normal")
        if self.status_var.get() == "크롤링 진행 중...":
            self.status_var.set("작업 완료")
        self.poll_log()

def launch_gui():
    root = tk.Tk()
    MapleCommentFinderApp(root)
    root.mainloop()

if __name__ == "__main__":
    launch_gui()