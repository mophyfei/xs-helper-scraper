import os
import time
import argparse
import requests
from bs4 import BeautifulSoup
import subprocess
from urllib.parse import urljoin
import logging
import sys
from tqdm import tqdm
from markdownify import markdownify as md

# Configuration
BASE_URL = "https://xshelp.xq.com.tw/XSHelp/"
BACKUP_DIR = os.environ.get("BACKUP_DIR", "xs-helper backup")
MASTER_MD_FILE = os.path.join(BACKUP_DIR, "all_documentation.md")
LOG_FILE = "scraper.log"
CI_MODE = os.environ.get("CI", "").lower() in ("true", "1")

# Setup logging
logging.basicConfig(
    level=logging.ERROR, # Only log errors to console/file to keep progress bar clean
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
    ]
)

def get_soup(url):
    try:
        resp = requests.get(url, timeout=30)
        resp.encoding = 'utf-8'
        if resp.status_code == 200:
            return BeautifulSoup(resp.text, 'html.parser')
    except Exception as e:
        logging.error(f"Error fetching {url}: {e}")
    return None

def sanitize_filename(name):
    return "".join(c if c.isalnum() or c in (' ', '-', '_') else '_' for c in name).strip()

def discover_all_items():
    print("Scanning site structure... (This may take a moment)")
    soup = get_soup(BASE_URL)
    if not soup:
        print("Failed to load base URL.")
        return []

    items_to_download = []
    
    # Sidebar structure
    sidebar = soup.select('li.has-sub')
    for category_li in sidebar:
        cat_link = category_li.find('a', href="javascript:void(0);")
        if not cat_link: continue
            
        category_name = cat_link.get_text(strip=True)
        
        sub_ul = category_li.find('ul')
        if not sub_ul: continue
            
        sub_links = sub_ul.find_all('a')
        for sub_link in sub_links:
            sub_name = sub_link.get_text(strip=True)
            sub_href = sub_link.get('href')
            
            if not sub_href or 'lists?a=' not in sub_href:
                continue
                
            full_sub_url = urljoin(BASE_URL, sub_href)
            
            # Get items from the list page
            sub_soup = get_soup(full_sub_url)
            if not sub_soup: continue

            links = sub_soup.find_all('a', href=True)
            # Filter for help items in this list
            # Usually href="/XSHelp/?HelpName=..."
            
            for link in links:
                href = link.get('href')
                if '/XSHelp/?HelpName=' in href and 'group=' in href:
                    item_name = link.get_text(strip=True)
                    item_url = urljoin(BASE_URL, href)
                    
                    items_to_download.append({
                        'category': category_name,
                        'subcategory': sub_name,
                        'name': item_name,
                        'url': item_url
                    })
            
            # Simple progress indicator for discovery
            print(f"  Found {len(items_to_download)} items so far...", end='\r')

    print(f"\nDiscovery complete. Total items found: {len(items_to_download)}")
    # Deduplicate based on URL
    unique_items = {v['url']: v for v in items_to_download}.values()
    return list(unique_items)

def clean_text(text):
    """清除 NBSP 等特殊空白字元。"""
    return text.replace('\u00a0', ' ').strip()

def extract_field_page_to_md(content_div):
    """從欄位頁面（報價/資料/選股）的 table 結構擷取乾淨的 Markdown。"""
    inner = content_div.find('div', class_='content-txt') or content_div
    table = inner.find('table')
    if not table:
        return None

    # 解析 table 中的 key-value 行
    data = {}
    for row in table.find_all('tr'):
        cells = row.find_all(['th', 'td'])
        if len(cells) >= 2:
            key = cells[0].get_text(strip=True)
            data[key] = cells[1]

    if '欄位名稱' not in data:
        return None

    parts = []

    # 標題
    field_name = clean_text(data['欄位名稱'].get_text())
    parts.append(f"# {field_name}\n")

    # 語法區塊
    if '語法' in data:
        code_tag = data['語法'].find('code')
        if code_tag:
            syntax_lines = code_tag.get_text().strip()
        else:
            syntax_lines = data['語法'].get_text().strip()
        parts.append("## 語法\n")
        parts.append(f"```xs\n{syntax_lines}\n```\n")

    # 屬性表格（欄位分類、單位、格式、支援腳本等）
    attr_rows = []
    attr_keys = ['欄位分類', '單位', '格式', '支援腳本', '可用頻率', '支援商品']
    for k in attr_keys:
        if k in data:
            # 支援腳本的 span tags 需要用空格分隔
            spans = data[k].find_all('span')
            if spans:
                val = ' '.join(s.get_text(strip=True) for s in spans)
            else:
                val = clean_text(data[k].get_text())
            if val:
                attr_rows.append(f"| {k} | {val} |")

    if attr_rows:
        parts.append("| 屬性 | 值 |")
        parts.append("|---|---|")
        parts.extend(attr_rows)
        parts.append("")

    # 說明
    if '說明' in data:
        desc_div = data['說明'].find('div')
        if desc_div:
            desc_text = md(str(desc_div), heading_style="ATX").strip()
        else:
            desc_text = clean_text(data['說明'].get_text())
        desc_text = desc_text.replace('\u00a0', ' ')
        parts.append(f"## 說明\n")
        parts.append(f"{desc_text}\n")

    return "\n".join(parts) if len(parts) > 1 else None

def extract_content_to_md(soup):
    """從 HTML soup 中擷取 div.content-txt 的內容，轉換為乾淨的 Markdown。"""
    content_div = soup.find('div', class_='content-txt')
    if not content_div:
        return None

    # 偵測頁面類型：欄位頁面（有 table）vs 函數頁面（有 fnc-title）
    inner = content_div.find('div', class_='content-txt') or content_div
    if inner.find('table'):
        result = extract_field_page_to_md(content_div)
        if result:
            return result

    parts = []

    # 函數頁面：div.fnc-title + span.fnc-tag
    title_div = content_div.find('div', class_='fnc-title')
    if title_div:
        tag_span = title_div.find('span', class_='fnc-tag')
        tag_text = tag_span.get_text(strip=True) if tag_span else ""
        if tag_span:
            tag_span.decompose()
        title_text = title_div.get_text(strip=True).rstrip(' -')
        if tag_text:
            parts.append(f"# {title_text}（{tag_text}）\n")
        else:
            parts.append(f"# {title_text}\n")

    # 遍歷內容區塊：section-title + 對應的 syntax/desc
    children = list(inner.children)
    i = 0
    while i < len(children):
        child = children[i]
        if hasattr(child, 'get') and child.get('class'):
            classes = child.get('class', [])
            if 'section-title' in classes:
                section_name = child.get_text(strip=True).rstrip('：:')
                parts.append(f"## {section_name}\n")
            elif 'syntax' in classes or 'desc' in classes:
                md_text = md(str(child), heading_style="ATX", code_language="xs")
                parts.append(md_text.strip() + "\n")
        i += 1

    return "\n".join(parts) if parts else None

def download_files(items, force=False):
    """下載文件並直接存為乾淨的 Markdown 格式。

    Args:
        items: 要下載的項目列表
        force: 若為 True，則強制重新下載所有頁面（忽略既有檔案）
    """
    skipped = 0
    downloaded = 0
    for item in tqdm(items, desc="Downloading", unit="file"):
        safe_cat = sanitize_filename(item['category'])
        safe_sub = sanitize_filename(item['subcategory'])
        safe_name = sanitize_filename(item['name'])

        save_dir = os.path.join(BACKUP_DIR, safe_cat, safe_sub)
        os.makedirs(save_dir, exist_ok=True)

        file_path = os.path.join(save_dir, f"{safe_name}.md")

        # Skip if already exists (unless force mode)
        if not force:
            old_html_path = os.path.join(save_dir, f"{safe_name}.html")
            if os.path.exists(file_path) or os.path.exists(old_html_path):
                skipped += 1
                continue

        # Download and extract content
        soup = get_soup(item['url'])
        if soup:
            try:
                md_content = extract_content_to_md(soup)
                if md_content:
                    with open(file_path, "w", encoding="utf-8") as f:
                        f.write(md_content)
                else:
                    # Fallback: 整頁轉 markdown
                    with open(file_path, "w", encoding="utf-8") as f:
                        f.write(md(str(soup), heading_style="ATX"))
            except Exception as e:
                logging.error(f"Error saving {file_path}: {e}")
                continue

        downloaded += 1
        # Polite delay
        time.sleep(0.1)

    mode_str = "full refresh" if force else "incremental"
    print(f"Download complete ({mode_str}): {downloaded} new, {skipped} skipped")

def convert_existing_html_to_md():
    """將 xs-helper backup 中既有的 .html 檔案轉換為 .md，轉換後刪除原 HTML。"""
    html_files = []
    for root, dirs, files in os.walk(BACKUP_DIR):
        for file in files:
            if file.endswith(".html"):
                html_files.append(os.path.join(root, file))

    if not html_files:
        print("No HTML files to convert.")
        return

    converted = 0
    for html_path in tqdm(html_files, desc="Converting HTML→MD", unit="file"):
        md_path = html_path.rsplit('.html', 1)[0] + '.md'

        # 如果 MD 已存在就跳過
        if os.path.exists(md_path):
            os.remove(html_path)
            continue

        try:
            with open(html_path, "r", encoding="utf-8") as f:
                content = f.read()

            soup = BeautifulSoup(content, 'html.parser')
            md_content = extract_content_to_md(soup)

            if not md_content:
                # Fallback: 擷取 content-txt 或整頁轉換
                main_content = soup.find('div', class_='content-txt')
                if not main_content:
                    main_content = soup.find('body')
                html_str = str(main_content) if main_content else content
                md_content = md(html_str, heading_style="ATX")

            with open(md_path, "w", encoding="utf-8") as f:
                f.write(md_content)

            os.remove(html_path)
            converted += 1

        except Exception as e:
            logging.error(f"Error converting {html_path}: {e}")

    print(f"Conversion complete: {converted} files converted from HTML to MD.")

def reconvert_raw_table_md():
    """重新轉換既有的 raw table 格式 MD 檔案為乾淨格式。"""
    import re
    raw_table_files = []
    for root, dirs, files in os.walk(BACKUP_DIR):
        for file in files:
            if not file.endswith(".md"):
                continue
            path = os.path.join(root, file)
            if os.path.abspath(path) == os.path.abspath(MASTER_MD_FILE):
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    first_line = f.readline().strip()
                # 偵測 raw table 格式：第一行是 | ... | ... |
                if re.match(r'^\|.*\|.*\|$', first_line):
                    raw_table_files.append(path)
            except Exception:
                continue

    if not raw_table_files:
        print("No raw table MD files to reconvert.")
        return

    converted = 0
    for md_path in tqdm(raw_table_files, desc="Reconverting table MD", unit="file"):
        try:
            with open(md_path, "r", encoding="utf-8") as f:
                content = f.read()

            # 解析 raw table 格式
            lines = content.strip().split('\n')
            data = {}
            for line in lines:
                # 跳過分隔線 | --- | --- |
                if re.match(r'^\|\s*-+\s*\|', line):
                    continue
                cells = [c.strip() for c in line.split('|')]
                cells = [c for c in cells if c]  # 移除空字串
                if len(cells) >= 2:
                    data[cells[0]] = cells[1]

            if '欄位名稱' not in data:
                continue

            parts = []

            # 標題
            field_name = data['欄位名稱'].replace('\u00a0', ' ')
            parts.append(f"# {field_name}\n")

            # 語法
            if '語法' in data:
                syntax_raw = data['語法']
                # 移除 ``` 包裹
                syntax_raw = re.sub(r'^`{1,3}\s*', '', syntax_raw)
                syntax_raw = re.sub(r'\s*`{1,3}$', '', syntax_raw)
                # 用分號分割多行語法
                syntax_lines = [s.strip() for s in syntax_raw.split(';') if s.strip()]
                syntax_text = ';\n'.join(syntax_lines) + ';' if syntax_lines else syntax_raw
                parts.append("## 語法\n")
                parts.append(f"```xs\n{syntax_text}\n```\n")

            # 屬性表
            attr_keys = ['欄位分類', '單位', '格式', '支援腳本', '可用頻率', '支援商品']
            attr_rows = []
            for k in attr_keys:
                if k in data:
                    val = data[k].replace('\u00a0', ' ')
                    if val:
                        attr_rows.append(f"| {k} | {val} |")
            if attr_rows:
                parts.append("| 屬性 | 值 |")
                parts.append("|---|---|")
                parts.extend(attr_rows)
                parts.append("")

            # 說明
            if '說明' in data:
                desc = data['說明'].replace('\u00a0', ' ')
                parts.append(f"## 說明\n")
                parts.append(f"{desc}\n")

            new_content = "\n".join(parts)
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(new_content)
            converted += 1

        except Exception as e:
            logging.error(f"Error reconverting {md_path}: {e}")

    print(f"Reconversion complete: {converted} raw table MD files cleaned up.")

def consolidate_to_markdown():
    """將所有 .md 檔案彙整成一個 all_documentation.md。"""
    print("Consolidating files into Markdown...")

    if os.path.exists(MASTER_MD_FILE):
        os.remove(MASTER_MD_FILE)

    with open(MASTER_MD_FILE, "w", encoding="utf-8") as master:
        master.write("# XS Helper Complete Documentation\n\n")
        master.write(f"Generated on {time.strftime('%Y-%m-%d')}\n\n")

        for root, dirs, files in os.walk(BACKUP_DIR):
            if ".git" in root:
                continue

            dirs.sort()
            files.sort()

            for file in files:
                if not file.endswith(".md"):
                    continue
                # 跳過 all_documentation.md 本身
                path = os.path.join(root, file)
                if os.path.abspath(path) == os.path.abspath(MASTER_MD_FILE):
                    continue

                rel_path = os.path.relpath(path, BACKUP_DIR)
                parts = rel_path.split(os.sep)
                file_name_no_ext = os.path.splitext(file)[0]

                try:
                    with open(path, "r", encoding="utf-8") as f:
                        md_content = f.read()

                    master.write(f"---\n")
                    master.write(f"## {file_name_no_ext}\n")
                    master.write(f"**Path:** {' > '.join(parts[:-1])}\n\n")
                    master.write(md_content)
                    master.write("\n\n")

                except Exception as e:
                    logging.error(f"Error reading {path}: {e}")

    print(f"Consolidation complete: {MASTER_MD_FILE}")

def git_operations():
    """Git 同步操作：自動偵測 CI 或本地環境。

    CI 模式（GitHub Actions）：假設已在 cloned repo 內，只需 add + commit + push。
    本地模式：完整的 init → remote → fetch → README → commit → pull → push 流程。
    """
    if CI_MODE:
        _git_operations_ci()
    else:
        _git_operations_local()


def _git_operations_ci():
    """CI 環境（GitHub Actions）的 git 操作。
    假設工作目錄已經是 clone 下來的 xs-helper repo。
    """
    print("Syncing with GitHub (CI mode)...")

    subprocess.run(
        ["git", "config", "user.name", "github-actions[bot]"],
        check=True
    )
    subprocess.run(
        ["git", "config", "user.email", "github-actions[bot]@users.noreply.github.com"],
        check=True
    )

    # Add backup folder
    subprocess.run(["git", "add", BACKUP_DIR], check=True)

    # Commit
    commit_msg = f"Update docs: {time.strftime('%Y-%m-%d %H:%M:%S')}"
    commit_res = subprocess.run(
        ["git", "commit", "-m", commit_msg],
        capture_output=True, text=True
    )

    if commit_res.returncode == 0:
        print("✓ Changes committed")
    else:
        combined_out = (commit_res.stdout or "") + (commit_res.stderr or "")
        if "nothing to commit" in combined_out.lower():
            print("No new changes to commit. Skipping push.")
            return
        else:
            print(f"Commit issue: {combined_out}")
            return

    # Push
    push_res = subprocess.run(
        ["git", "push"],
        capture_output=True, text=True
    )
    if push_res.returncode == 0:
        print("✓ Successfully pushed to GitHub!")
    else:
        print(f"❌ Push failed: {push_res.stderr}")
        sys.exit(1)

    print("✓ CI sync complete")


def _git_operations_local():
    """本地環境的 git 操作（原有邏輯）。"""
    REPO_URL = "https://github.com/mophyfei/xs-helper.git"
    print("Syncing with GitHub (local mode)...")

    # Init if needed
    if not os.path.exists(".git"):
        print("Initializing Git repository...")
        subprocess.run(["git", "init"], check=True)

    # Configure Remote
    try:
        # Check if origin exists
        result = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True)
        if result.returncode == 0:
            current_url = result.stdout.strip()
            if current_url != REPO_URL:
                print(f"Updating remote origin to {REPO_URL}...")
                subprocess.run(["git", "remote", "set-url", "origin", REPO_URL], check=True)
        else:
            # Does not exist
            print(f"Adding remote origin: {REPO_URL}...")
            subprocess.run(["git", "remote", "add", "origin", REPO_URL], check=True)

    except Exception as e:
        print(f"Git Config Error: {e}")
        print("無法配置 Git remote，跳過同步。")
        return

    # Step 1: Fetch remote to get latest info
    print("Fetching remote repository...")
    try:
        subprocess.run(["git", "fetch", "origin"], check=True, capture_output=True)
    except Exception as e:
        print(f"Warning: Failed to fetch from remote: {e}")
        print("繼續執行本地操作...")

    # Step 2: Download README.md from remote if it exists
    print("Downloading latest README.md from remote...")
    try:
        # Check if README.md exists on remote
        check_readme = subprocess.run(
            ["git", "ls-tree", "-r", "origin/master", "--name-only"],
            capture_output=True, text=True
        )
        if "README.md" in check_readme.stdout:
            # Download README.md from remote
            subprocess.run(
                ["git", "checkout", "origin/master", "--", "README.md"],
                check=True, capture_output=True
            )
            print("✓ README.md updated from remote")
        else:
            print("No README.md found on remote")
    except Exception as e:
        print(f"Note: Could not download README.md from remote: {e}")

    # Step 3: Identify current branch
    branch_res = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True)
    current_branch = branch_res.stdout.strip()
    if not current_branch:
        current_branch = "master"  # Fallback
    print(f"Current branch: {current_branch}")

    # Step 4: Add and commit only the backup folder
    print("Committing backup folder changes...")
    try:
        subprocess.run(["git", "add", BACKUP_DIR], check=True)

        commit_msg = f"Update docs: {time.strftime('%Y-%m-%d %H:%M:%S')}"
        commit_res = subprocess.run(["git", "commit", "-m", commit_msg], capture_output=True, text=True)

        if commit_res.returncode == 0:
            print("✓ Changes committed locally")
        else:
            combined_out = (commit_res.stdout or "") + (commit_res.stderr or "")
            if "nothing to commit" in combined_out.lower():
                print("No new changes to commit")
            else:
                print(f"Commit status: {combined_out}")
    except Exception as e:
        print(f"Commit error: {e}")
        return

    # Step 5: Check for divergence before pulling
    print("Checking sync status with remote...")
    try:
        # Get local and remote commit hashes
        local_hash = subprocess.run(
            ["git", "rev-parse", current_branch],
            capture_output=True, text=True, check=True
        ).stdout.strip()

        remote_hash = subprocess.run(
            ["git", "rev-parse", f"origin/{current_branch}"],
            capture_output=True, text=True, check=True
        ).stdout.strip()

        if local_hash == remote_hash:
            print("✓ Already up to date with remote")
        else:
            # Check if we can fast-forward
            merge_base = subprocess.run(
                ["git", "merge-base", current_branch, f"origin/{current_branch}"],
                capture_output=True, text=True
            ).stdout.strip()

            if merge_base == remote_hash:
                print("✓ Local is ahead of remote, ready to push")
            elif merge_base == local_hash:
                print("Remote is ahead, pulling changes...")
                pull_res = subprocess.run(
                    ["git", "pull", "origin", current_branch, "--ff-only"],
                    capture_output=True, text=True
                )
                if pull_res.returncode == 0:
                    print("✓ Successfully pulled remote changes")
                else:
                    print("Note: Could not fast-forward pull")
            else:
                print("\n⚠ 注意：本地和遠端分支已分歧")
                print("本地和遠端都有各自的新提交。")
                print("由於我們只同步 'xs-helper backup' 資料夾，這通常不會有問題。")
                print("嘗試使用 rebase 來整合變更...")

                # Try to rebase
                rebase_res = subprocess.run(
                    ["git", "pull", "origin", current_branch, "--rebase"],
                    capture_output=True, text=True
                )
                if rebase_res.returncode == 0:
                    print("✓ Successfully rebased with remote changes")
                else:
                    print("\n❌ 無法自動合併變更")
                    print("錯誤訊息：")
                    print(rebase_res.stderr)
                    print("\n建議手動處理：")
                    print("1. 執行: git pull origin master --rebase")
                    print("2. 解決任何衝突")
                    print("3. 執行: git rebase --continue")
                    print("4. 執行: git push origin master")
                    return

    except Exception as e:
        print(f"Warning: Could not check sync status: {e}")

    # Step 6: Push to remote
    print("Pushing to remote...")
    try:
        push_res = subprocess.run(
            ["git", "push", "-u", "origin", current_branch],
            capture_output=True, text=True
        )

        if push_res.returncode == 0:
            print("✓ Successfully pushed to GitHub!")
        else:
            print("\n❌ Push 失敗")
            print("錯誤訊息：")
            print(push_res.stderr)
            print("\n可能的原因：")
            print("- 遠端有新的提交，需要先 pull")
            print("- 網路連線問題")
            print("- 權限問題（需要設定 SSH key 或 Personal Access Token）")
            return

    except Exception as e:
        print(f"\n❌ Push 過程發生錯誤: {e}")
        print("Git 同步未完成，但備份檔案已在本地保存。")
        return

    print("\n" + "="*60)
    print("✓ 備份完成！所有變更已同步到 GitHub")
    print("="*60)

def main():
    parser = argparse.ArgumentParser(description="XS Helper Documentation Scraper")
    parser.add_argument(
        "--full", action="store_true",
        help="強制重新下載所有頁面（忽略既有檔案）"
    )
    parser.add_argument(
        "--no-git", action="store_true",
        help="跳過 git 操作（僅下載和轉換）"
    )
    args = parser.parse_args()

    if not os.path.exists(BACKUP_DIR):
        os.makedirs(BACKUP_DIR)

    mode = "full refresh" if args.full else "incremental"
    env = "CI" if CI_MODE else "local"
    print(f"Mode: {mode} | Environment: {env} | Backup dir: {BACKUP_DIR}")
    print()

    # Step 0: 將既有的 HTML 檔案轉換為 MD，並清理 raw table 格式
    convert_existing_html_to_md()
    reconvert_raw_table_md()

    items = discover_all_items()
    if items:
        download_files(items, force=args.full)
        consolidate_to_markdown()
        if not args.no_git:
            git_operations()
    else:
        print("No items found to download.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nOperation cancelled by user.")
    except Exception as e:
        print(f"\nCritical Error: {e}")
        logging.exception("Critical fail")
        sys.exit(1)
