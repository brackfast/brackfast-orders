"""The symbol boxes' list: the market's symbols matching what is typed, shared by Brackfast Orders (the top bar's
symbol field, the type-to-switch box) and Brackfast Charts (type-to-switch, the watchlist's +). The matches come from
the gateway's symbol search (SearchSymbols: IB, the Brackfast Gateway) or its list of assets (GetAssets) searched
here; the ranking is the gateway's (``brackfast_gateway.search``)."""

from __future__ import annotations

from imgui_bundle import imgui

from brackfast_gateway.search import SEARCH_LIMIT, AssetSearch

__all__ = ["SEARCH_LIMIT", "AssetSearch", "LIST_WIDTH", "SymbolList"]

LIST_WIDTH = 24                                     # the list's width in font sizes
FAINT = imgui.ImVec4(0.55, 0.57, 0.62, 1.0)


class SymbolList:
	"""Under a symbol box: the matches, a row each with the name faint beside it. Up / Down move the highlight
	(none at first: Enter takes what is typed; ``highlighted``), a click picks one (``draw`` returns it)."""

	def __init__(self) -> None:
		self.match_at = -1                           # the row highlighted
		self._query = ""
		self._matches: list[str] = []

	@property
	def highlighted(self) -> str:
		"""The symbol highlighted ("": none)."""
		return self._matches[self.match_at] if 0 <= self.match_at < len(self._matches) else ""

	def draw(self, query: str, found: list, loading: bool | str = False, width: float = 0.0) -> str:
		"""The rows for ``found`` (the matches of ``query``); ``loading``: nothing to show yet, the line shown meanwhile
		(True: "loading the market's symbols ..."). Returns the symbol clicked ("": none)."""
		if query != self._query:
			self._query, self.match_at = query, -1
		self._matches = [a.symbol for a in found]
		if not query.strip():
			return ""
		if not found:
			if loading:
				imgui.text_colored(FAINT, loading if isinstance(loading, str) else "loading the market's symbols ...")
			return ""
		if imgui.is_key_pressed(imgui.Key.down_arrow):
			self.match_at = min(self.match_at + 1, len(found) - 1)
		if imgui.is_key_pressed(imgui.Key.up_arrow):
			self.match_at = max(self.match_at - 1, -1)
		width = width or imgui.get_font_size() * LIST_WIDTH
		col_w = max(imgui.calc_text_size(a.symbol).x for a in found) + 12
		faint = imgui.get_color_u32(FAINT)
		normal = imgui.get_color_u32(imgui.Col_.text)
		picked = ""
		for i, a in enumerate(found):
			start = imgui.get_cursor_screen_pos()
			if imgui.selectable(f"##match{i}", i == self.match_at, 0, imgui.ImVec2(width, 0))[0]:
				picked = a.symbol
			if imgui.is_item_hovered() and imgui.get_io().mouse_delta.x ** 2 + imgui.get_io().mouse_delta.y ** 2 > 0:
				self.match_at = i                        # (the mouse moved onto it: highlighted, as the keys do)
			dl = imgui.get_window_draw_list()
			dl.add_text(start, normal, a.symbol)
			name, room = a.name, width - col_w - 4
			if imgui.calc_text_size(name).x > room:
				while name and imgui.calc_text_size(name + "...").x > room:
					name = name[:-1]
				name = name.rstrip() + "..."
			dl.add_text(imgui.ImVec2(start.x + col_w, start.y), faint, name)
		return picked
