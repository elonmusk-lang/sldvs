import os
import re
import json
import asyncio
import logging
import concurrent.futures
from typing import Optional, Dict, List, Tuple
from urllib.parse import quote, urljoin, urlparse
from functools import partial

import requests
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    InlineQueryResultArticle, InputTextMessageContent,
    CallbackQuery
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, filters, ContextTypes, InlineQueryHandler
)
from telegram.constants import ParseMode

# ============================================================
# CONFIGURATION
# ============================================================

API_KEY = "prince"
BASE_URL = "https://api.princetechn.com/api"
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8713564669:AAF6bW46uCxgY9O8Dn6hrDJxZtiDhWDteQE")
WEBSITE_URL = "https://stream-nine-hazel.vercel.app"
RESULTS_PER_PAGE = 6

# Thread pool for concurrent API calls
executor = concurrent.futures.ThreadPoolExecutor(max_workers=10)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)


def html_escape(text: str) -> str:
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    text = text.replace('"', "&quot;")
    text = text.replace("'", "&#x27;")
    return text


def run_sync(func, *args, **kwargs):
    """Run a synchronous function in a thread pool."""
    return asyncio.get_event_loop().run_in_executor(executor, partial(func, *args, **kwargs))


class PrinceTechAPI:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "Accept": "*/*"
        })

    def search_xnxx(self, query: str) -> List[Dict]:
        try:
            resp = self.session.get(f"{BASE_URL}/search/xnxxsearch", params={"apikey": self.api_key, "query": query}, timeout=15)
            data = resp.json()
            return data.get("results", []) if data.get("success") else []
        except Exception as e:
            logger.error(f"XNXX search error: {e}")
            return []

    def search_xvideos(self, query: str) -> List[Dict]:
        try:
            resp = self.session.get(f"{BASE_URL}/search/xvideossearch", params={"apikey": self.api_key, "query": query}, timeout=15)
            data = resp.json()
            return data.get("results", []) if data.get("success") else []
        except Exception as e:
            logger.error(f"XVideos search error: {e}")
            return []

    def search_all(self, query: str) -> Dict[str, List[Dict]]:
        # Run both searches concurrently using threads
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            xnxx_future = pool.submit(self.search_xnxx, query)
            xvideos_future = pool.submit(self.search_xvideos, query)
            xnxx_results = xnxx_future.result(timeout=20)
            xvideos_results = xvideos_future.result(timeout=20)
        return {"xnxx": xnxx_results[:20], "xvideos": xvideos_results[:20]}

    def get_xvideos_download(self, url: str) -> Optional[Dict]:
        try:
            resp = self.session.get(f"{BASE_URL}/download/xvideosdl", params={"apikey": self.api_key, "url": url}, timeout=20)
            data = resp.json()
            return data.get("result") if data.get("success") else None
        except Exception as e:
            logger.error(f"XVideos download error: {e}")
            return None

    def get_xnxx_download(self, url: str) -> Optional[Dict]:
        try:
            resp = self.session.get(f"{BASE_URL}/download/xnxxdl", params={"apikey": self.api_key, "url": url}, timeout=20)
            data = resp.json()
            return data.get("result") if data.get("success") else None
        except Exception as e:
            logger.error(f"XNXX download error: {e}")
            return None

    def fetch_hls_playlist(self, hls_url: str) -> Optional[List[Tuple]]:
        try:
            resp = self.session.get(hls_url, timeout=15)
            if resp.status_code != 200:
                return None
            
            content = resp.text
            parsed = urlparse(hls_url)
            base_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path.rsplit('/', 1)[0]}/"
            
            streams = []
            current_info = {}
            
            for line in content.strip().split('\n'):
                if line.startswith('#EXT-X-STREAM-INF:'):
                    bw_match = re.search(r'BANDWIDTH=(\d+)', line)
                    res_match = re.search(r'RESOLUTION=(\d+x\d+)', line)
                    name_match = re.search(r'NAME="([^"]+)"', line)
                    
                    current_info = {
                        'bandwidth': bw_match.group(1) if bw_match else "?",
                        'resolution': res_match.group(1) if res_match else "?",
                        'quality': name_match.group(1) if name_match else "?"
                    }
                elif not line.startswith('#') and line.strip() and current_info:
                    stream_url = urljoin(base_url, line.strip())
                    streams.append((
                        current_info['bandwidth'],
                        current_info['resolution'],
                        stream_url,
                        current_info['quality']
                    ))
                    current_info = {}
            
            return streams
        except Exception as e:
            logger.error(f"HLS fetch error: {e}")
            return None

    def download_thumbnail(self, thumb_url: str) -> Optional[bytes]:
        if not thumb_url or not thumb_url.startswith("http"):
            return None
        try:
            resp = self.session.get(thumb_url, timeout=10)
            if resp.status_code == 200 and len(resp.content) > 1000:
                return resp.content
            return None
        except Exception as e:
            logger.error(f"Thumbnail download error: {e}")
            return None


class PornBot:
    def __init__(self, api: PrinceTechAPI):
        self.api = api
        self.user_sessions: Dict[int, Dict] = {}
        self.dl_id_counter = 0
        self.dl_url_map: Dict[str, tuple] = {}

    def _store_dl_url(self, source: str, url: str) -> str:
        self.dl_id_counter += 1
        dl_id = f"d{self.dl_id_counter}"
        self.dl_url_map[dl_id] = (source, url)
        return dl_id

    def _get_dl_url(self, dl_id: str) -> Optional[tuple]:
        return self.dl_url_map.get(dl_id)
    
    def _make_stream_url(self, hls_url: str, title: str = "") -> str:
        encoded_url = quote(hls_url, safe='')
        encoded_title = quote(title[:60], safe='')
        return f"{WEBSITE_URL}/?url={encoded_url}&title={encoded_title}"

    def _get_session_source(self, user_id: int, source: str):
        """Get current session and results for a user/source."""
        session = self.user_sessions.get(user_id)
        if not session:
            return None, None
        
        if session.get("type") == "all":
            results = session.get(f"{source}_results", [])
        else:
            results = session.get("results", [])
        
        return session, results

    async def _send_or_edit(self, update: Update, text: str, reply_markup=None, disable_preview=False):
        if update.callback_query:
            try:
                await update.callback_query.delete_message()
            except:
                pass
            return await update.effective_chat.send_message(
                text, reply_markup=reply_markup, 
                disable_web_page_preview=disable_preview,
                parse_mode=ParseMode.HTML
            )
        else:
            return await update.message.reply_text(
                text, reply_markup=reply_markup, 
                disable_web_page_preview=disable_preview,
                parse_mode=ParseMode.HTML
            )

    async def _send_photo_with_buttons(self, update: Update, thumb_bytes: bytes, caption: str, reply_markup=None):
        if update.callback_query:
            try:
                await update.callback_query.delete_message()
            except:
                pass
            return await update.effective_chat.send_photo(
                photo=thumb_bytes,
                caption=caption,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML
            )
        else:
            return await update.message.reply_photo(
                photo=thumb_bytes,
                caption=caption,
                reply_markup=reply_markup,
                parse_mode=ParseMode.HTML
            )

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await update.message.reply_text(
            "🎬 <b>Adult Content Search &amp; Download Bot</b> 🎬\n\n"
            "Search videos from XNXX &amp; XVideos and stream/download them!\n\n"
            "🔍 <b>/search</b> &lt;query&gt; - Search both sources\n"
            "🔍 <b>/xnxx</b> &lt;query&gt; - Search XNXX only\n"
            "🔍 <b>/xvid</b> &lt;query&gt; - Search XVideos only\n"
            "📥 Send a video URL to get options\n\n"
            "⚡ Stream directly on our web player!",
            parse_mode=ParseMode.HTML
        )

    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self.start(update, context)

    async def search_all(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await update.message.reply_text("Usage: /search &lt;query&gt;")
            return
        
        query = " ".join(context.args)
        user_id = update.effective_user.id
        
        msg = await update.message.reply_text("🔍 <b>Searching both sources...</b>", parse_mode=ParseMode.HTML)
        
        # Run search in thread pool for speed
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(executor, self.api.search_all, query)

        self.user_sessions[user_id] = {
            "type": "all", "query": query,
            "xnxx_results": results["xnxx"], "xvideos_results": results["xvideos"],
            "source_page": "xnxx", "xnxx_page": 0, "xvideos_page": 0
        }

        await msg.delete()

        if not any(results.values()):
            await update.message.reply_text("❌ No results found. Try a different search term.")
            return

        xnxx_count = len(results['xnxx'])
        xvideos_count = len(results['xvideos'])
        
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"📹 XNXX ({xnxx_count} videos)", callback_data="s_x"),
             InlineKeyboardButton(f"🎬 XVideos ({xvideos_count} videos)", callback_data="s_v")],
            [InlineKeyboardButton("❌ Close", callback_data="cl")]
        ])
        
        await update.message.reply_text(
            f"✅ <b>Found {xnxx_count + xvideos_count} results for:</b> <code>{html_escape(query)}</code>\n\nChoose a source to browse:",
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard
        )

    async def search_xnxx(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await update.message.reply_text("Usage: /xnxx &lt;query&gt;")
            return
        query = " ".join(context.args)
        user_id = update.effective_user.id
        
        msg = await update.message.reply_text("🔍 <b>Searching XNXX...</b>", parse_mode=ParseMode.HTML)
        
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(executor, self.api.search_xnxx, query)
        await msg.delete()
        
        if not results:
            await update.message.reply_text("❌ No results found on XNXX.")
            return
        self.user_sessions[user_id] = {"type": "xnxx", "query": query, "results": results, "page": 0}
        await self._show_page(update, user_id, "xnxx", results, 0)

    async def search_xvideos(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not context.args:
            await update.message.reply_text("Usage: /xvid &lt;query&gt;")
            return
        query = " ".join(context.args)
        user_id = update.effective_user.id
        
        msg = await update.message.reply_text("🔍 <b>Searching XVideos...</b>", parse_mode=ParseMode.HTML)
        
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(executor, self.api.search_xvideos, query)
        await msg.delete()
        
        if not results:
            await update.message.reply_text("❌ No results found on XVideos.")
            return
        self.user_sessions[user_id] = {"type": "xvideos", "query": query, "results": results, "page": 0}
        await self._show_page(update, user_id, "xvideos", results, 0)

    async def _show_page(self, update: Update, user_id: int, source: str, results: List[Dict], page: int):
        total_pages = max(1, (len(results) + RESULTS_PER_PAGE - 1) // RESULTS_PER_PAGE)
        start_idx = page * RESULTS_PER_PAGE
        end_idx = min(start_idx + RESULTS_PER_PAGE, len(results))
        page_results = results[start_idx:end_idx]

        src_emoji = "📹" if source == "xnxx" else "🎬"
        src_name = "XNXX" if source == "xnxx" else "XVideos"
        
        text = f"{src_emoji} <b>{src_name}</b> &mdash; Page {page+1}/{total_pages}\n"
        text += f"📄 Results {start_idx+1}-{end_idx} of {len(results)}\n\n"

        keyboard = []
        for i, r in enumerate(page_results):
            t = r.get("title", "Untitled")
            safe_t = html_escape(t[:40] + ".." if len(t) > 40 else t)
            idx = start_idx + i
            prefix = "ix" if source == "xnxx" else "iv"
            keyboard.append([InlineKeyboardButton(f"{idx+1}. {safe_t}", callback_data=f"{prefix}_{idx}")])

        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"p{source[0]}_{page-1}"))
        if end_idx < len(results):
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"p{source[0]}_{page+1}"))
        if nav:
            keyboard.append(nav)

        session = self.user_sessions.get(user_id, {})
        if session.get("type") == "all":
            keyboard.append([InlineKeyboardButton("🔙 Back to Sources", callback_data="bk")])
        keyboard.append([InlineKeyboardButton("❌ Close", callback_data="cl")])

        await self._send_or_edit(update, text, reply_markup=InlineKeyboardMarkup(keyboard))

    async def button_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        user_id = update.effective_user.id
        data = query.data
        await query.answer()

        if data == "cl":
            try:
                await query.delete_message()
            except:
                pass
            if user_id in self.user_sessions:
                del self.user_sessions[user_id]
            return

        if data == "bk":
            session = self.user_sessions.get(user_id)
            if not session:
                await query.edit_message_text("Session expired. Use /search")
                return
            xnxx_count = len(session.get("xnxx_results", []))
            xvideos_count = len(session.get("xvideos_results", []))
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton(f"📹 XNXX ({xnxx_count} videos)", callback_data="s_x"),
                 InlineKeyboardButton(f"🎬 XVideos ({xvideos_count} videos)", callback_data="s_v")],
                [InlineKeyboardButton("❌ Close", callback_data="cl")]
            ])
            await self._send_or_edit(update, 
                f"✅ Results for: <b>{html_escape(session.get('query', ''))}</b>\nChoose source:",
                reply_markup=keyboard)
            return

        if data in ("s_x", "s_v"):
            source = "xnxx" if data == "s_x" else "xvideos"
            session = self.user_sessions.get(user_id)
            if not session:
                await self._send_or_edit(update, "Session expired. Use /search")
                return
            results = session.get(f"{source}_results", []) if session.get("type") == "all" else session.get("results", [])
            if not results:
                await self._send_or_edit(update, f"No results for {source.upper()}")
                return
            session["source_page"] = source
            await self._show_page(update, user_id, source, results, 0)
            return

        if data.startswith("px_") or data.startswith("pv_"):
            source = "xnxx" if data[1] == "x" else "xvideos"
            page = int(data.split("_")[1])
            session = self.user_sessions.get(user_id)
            if not session:
                return
            if session.get("type") == "all":
                results = session.get(f"{source}_results", [])
            else:
                results = session.get("results", [])
            session["page"] = page
            session["source_page"] = source
            await self._show_page(update, user_id, source, results, page)
            return

        if data.startswith("ix_") or data.startswith("iv_"):
            source = "xnxx" if data[1] == "x" else "xvideos"
            idx = int(data.split("_")[1])
            session = self.user_sessions.get(user_id)
            if not session:
                return
            if session.get("type") == "all":
                results = session.get(f"{source}_results", [])
            else:
                results = session.get("results", [])
            if idx >= len(results):
                await self._send_or_edit(update, "Result not found.")
                return
            result = results[idx]
            await self._show_video_info(update, source, result, idx)
            return

        if data.startswith("dl_"):
            dl_id = data.split("_", 1)[1]
            stored = self._get_dl_url(dl_id)
            if not stored:
                await self._send_or_edit(update, "Download link expired. Please search again.")
                return
            source, url = stored
            
            msg = await self._send_or_edit(update, "⏳ <b>Fetching download information...</b>")
            
            loop = asyncio.get_event_loop()
            dl_info = await loop.run_in_executor(
                executor, 
                self.api.get_xnxx_download if source == "xnxx" else self.api.get_xvideos_download,
                url
            )
            
            try:
                await msg.delete()
            except:
                pass
            
            if not dl_info:
                await self._send_or_edit(update, "❌ Failed to get download info.")
                return
            await self._show_download_options(update, source, dl_info)

    async def _show_video_info(self, update: Update, source: str, result: Dict, idx: int):
        """Show video info with thumbnail and action buttons."""
        raw_title = result.get("title", "Untitled")
        safe_title = html_escape(raw_title)
        
        video_url = result.get("link", "") if source == "xnxx" else result.get("url", "")
        dl_id = self._store_dl_url(source, video_url)
        
        # Get current source for back button
        session = self.user_sessions.get(update.effective_user.id, {})
        current_source = session.get("source_page", source)
        current_page = session.get("page", 0)
        
        # Main action buttons - REMOVED Refresh, added Back to Results only
        btns = [
            [InlineKeyboardButton("⬇️ Download / Stream Options", callback_data=f"dl_{dl_id}")],
            [InlineKeyboardButton("🔙 Back to Results", callback_data=f"p{current_source[0]}_{current_page}")],
            [InlineKeyboardButton("❌ Close", callback_data="cl")]
        ]
        keyboard = InlineKeyboardMarkup(btns)

        if source == "xnxx":
            thumb = result.get("image", "")
            text = (
                f"📹 <b>XNXX Video</b>\n\n"
                f"<b>{safe_title}</b>\n\n"
                f"🔗 {video_url}"
            )
            await self._send_or_edit(update, text, reply_markup=keyboard, disable_preview=True)
        else:
            duration = result.get("duration", "?")
            quality = result.get("quality", "")
            thumb = result.get("thumb", "")
            
            caption = (
                f"🎬 <b>XVideos Video</b>\n\n"
                f"<b>{safe_title}</b>\n"
                f"⏱ Duration: {html_escape(str(duration))}\n"
                f"📊 Quality: {html_escape(str(quality))}\n\n"
                f"🔗 {video_url}"
            )
            
            thumb_bytes = self.api.download_thumbnail(thumb) if thumb else None
            if thumb_bytes:
                try:
                    await self._send_photo_with_buttons(update, thumb_bytes, caption, reply_markup=keyboard)
                except Exception as e:
                    logger.error(f"Photo send error: {e}")
                    await self._send_or_edit(update, caption, reply_markup=keyboard, disable_preview=True)
            else:
                await self._send_or_edit(update, caption, reply_markup=keyboard, disable_preview=True)

    async def _show_download_options(self, update: Update, source: str, dl_info: Dict):
        """Show download/stream options - no refresh button, only Close and Back buttons."""
        
        # Determine source and page for back button
        session = self.user_sessions.get(update.effective_user.id, {})
        current_source = session.get("source_page", source)
        current_page = session.get("page", 0)
        
        raw_title = dl_info.get("title", "Untitled")
        safe_title = html_escape(raw_title)
        text = f"<b>{safe_title}</b>\n\n"

        btns = []
        thumbnail = None

        if source == "xvideos":
            views = dl_info.get("views", "N/A")
            likes = dl_info.get("likes", "N/A")
            size = dl_info.get("size", "N/A")
            thumbnail = dl_info.get("thumbnail", "")
            
            text += f"👁 Views: {html_escape(str(views))}\n"
            text += f"👍 Likes: {html_escape(str(likes))}\n"
            text += f"📦 Size: {html_escape(str(size))}\n\n"
            
            dl_url = dl_info.get("download_url", "")
            if dl_url:
                btns.append([InlineKeyboardButton("⬇️ Download MP4", url=dl_url)])
            
            # For XVideos, we use the download URL as a stream link
            if dl_url:
                btns.append([InlineKeyboardButton("▶️ Stream via Web Player", url=self._make_stream_url(dl_url, raw_title))])
        else:
            # XNXX
            duration = dl_info.get("duration", "N/A")
            thumbnail = dl_info.get("image", "") or dl_info.get("thumbnail", "")
            text += f"⏱ Duration: {html_escape(str(duration))}s\n\n"
            
            files = dl_info.get("files", {})
            
            if files.get("low"):
                btns.append([InlineKeyboardButton("⬇️ 240p MP4", url=files["low"])])
            if files.get("high"):
                btns.append([InlineKeyboardButton("⬇️ 360p MP4", url=files["high"])])
            
            # HLS Stream via website
            hls_url = files.get("HLS", "")
            if hls_url:
                streams = self.api.fetch_hls_playlist(hls_url)
                if streams:
                    text += "<b>Available Stream Qualities:</b>\n"
                    for bw, res, stream_url, quality in streams:
                        mbps = round(int(bw) / 1000000, 1) if bw != "?" else "?"
                        text += f"  • {html_escape(str(quality))} ({html_escape(str(res))}) - {mbps}Mbps\n"
                    
                    for bw, res, stream_url, quality in streams:
                        player_url = self._make_stream_url(stream_url, raw_title)
                        btns.append([InlineKeyboardButton(f"▶️ Stream {quality} via Web", url=player_url)])
                    
                    master_url = self._make_stream_url(hls_url, raw_title + " (Auto)")
                    btns.append([InlineKeyboardButton("🎯 Auto Quality (Web Player)", url=master_url)])
                else:
                    player_url = self._make_stream_url(hls_url, raw_title)
                    btns.append([InlineKeyboardButton("▶️ Stream via Web Player", url=player_url)])
        
        # Only Back to Results and Close buttons - NO refresh button
        btns.append([
            InlineKeyboardButton("🔙 Back to Results", callback_data=f"p{current_source[0]}_{current_page}"),
            InlineKeyboardButton("❌ Close", callback_data="cl")
        ])
        
        keyboard = InlineKeyboardMarkup(btns)

        # Try to send with thumbnail
        loop = asyncio.get_event_loop()
        thumb_bytes = await loop.run_in_executor(executor, self.api.download_thumbnail, thumbnail) if thumbnail else None
        if thumb_bytes:
            try:
                await self._send_photo_with_buttons(update, thumb_bytes, text, reply_markup=keyboard)
                return
            except:
                pass
        
        await self._send_or_edit(update, text, reply_markup=keyboard)

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        text = update.message.text.strip()
        match = re.search(r'https?://\S+', text)
        
        if match:
            url = match.group(0)
            msg = await update.message.reply_text("⏳ <b>Fetching video info...</b>", parse_mode=ParseMode.HTML)
            
            loop = asyncio.get_event_loop()
            
            if "xnxx" in url.lower():
                dl_info = await loop.run_in_executor(executor, self.api.get_xnxx_download, url)
                source = "xnxx"
            else:
                dl_info = await loop.run_in_executor(executor, self.api.get_xvideos_download, url)
                source = "xvideos"
            
            await msg.delete()
            
            if not dl_info:
                await update.message.reply_text("❌ Failed to fetch video info. Check the URL.")
                return
            await self._show_download_options(update, source, dl_info)
        else:
            context.args = text.split()
            await self.search_all(update, context)

    async def inline_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query_text = update.inline_query.query.strip()
        if not query_text:
            return

        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(executor, self.api.search_all, query_text)
        inline_results = []

        for i, r in enumerate(results.get("xnxx", [])[:3]):
            t = r.get("title", "Untitled")[:60]
            url = r.get("link", "")
            inline_results.append(InlineQueryResultArticle(
                id=f"xnxx_{i}", 
                title=f"📹 XNXX: {t[:40]}",
                description="Click to get download/stream options",
                input_message_content=InputTextMessageContent(
                    f"📹 <b>{html_escape(t[:50])}</b>\n\n🔗 {url}\n\nUse the bot to download or stream!",
                    parse_mode=ParseMode.HTML
                )
            ))

        for i, r in enumerate(results.get("xvideos", [])[:3]):
            t = r.get("title", "Untitled")[:60]
            url = r.get("url", "")
            inline_results.append(InlineQueryResultArticle(
                id=f"xvid_{i}", 
                title=f"🎬 XVideos: {t[:40]}",
                description="Click to get download/stream options",
                input_message_content=InputTextMessageContent(
                    f"🎬 <b>{html_escape(t[:50])}</b>\n\n🔗 {url}\n\nUse the bot to download or stream!",
                    parse_mode=ParseMode.HTML
                )
            ))

        await update.inline_query.answer(inline_results, cache_time=30)

    async def handle_error(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        logger.error(f"Error: {context.error}")


def main():
    api = PrinceTechAPI(API_KEY)
    bot = PornBot(api)
    
    # Build application with concurrent updates
    app = Application.builder().token(BOT_TOKEN).concurrent_updates(True).build()

    app.add_handler(CommandHandler("start", bot.start))
    app.add_handler(CommandHandler("help", bot.help_command))
    app.add_handler(CommandHandler("search", bot.search_all))
    app.add_handler(CommandHandler("xnxx", bot.search_xnxx))
    app.add_handler(CommandHandler("xvid", bot.search_xvideos))
    app.add_handler(CallbackQueryHandler(bot.button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bot.handle_message))
    app.add_handler(InlineQueryHandler(bot.inline_query))
    app.add_error_handler(bot.handle_error)

    print("🤖 Bot running with website streaming + thumbnails + threading...")
    print(f"🌐 Streaming URL: {WEBSITE_URL}")
    print("Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
