"""own_sheets_worker.py -- 10bg CAP4 N5: the script `own_sheets` sends to the host: a change made on a copy beside his file by
an Excel or Word of OpenFist's own, the swap once the copy was read back, the earlier version kept, and the way back."""
WORKER = r'''# OpenFist: a change to his spreadsheet or Word file, made on a copy; the file itself is only swapped for a copy that was read back.
import hashlib, json, os, re, shutil, sys, threading, time, zipfile
ASK = json.loads(__ASK__)
TOTAL = re.compile(r"^(?:(?:grand|sub)[\s-]?)?(?:totals?|sum)\s*:?$", re.I)


class No(Exception):
    pass


def full(p):
    return os.path.abspath(os.path.expanduser(p))


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def is_open(p):
    """Open in his own Excel or Word: the owner file it keeps beside it, or a lock on the file."""
    folder, name = os.path.split(p)
    for lock in ("~$" + name, "~$" + name[2:]):
        if os.path.exists(os.path.join(folder, lock)):
            return True
    try:
        with open(p, "r+b") as f:
            f.read(1)                                               # a lock on its bytes shows only when they are read
            return False
    except OSError:
        return True


# ------------------------------------------------------------------ Excel and Word
def letter(i):
    out, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def empty(v):
    return v is None or (isinstance(v, str) and not v.strip())


class Page:
    """The table on its sheet: the header's row, the rows of data and the total rows under it, read again after every change."""

    def __init__(self, page, head, names):
        self.page, self.head_at, self.names = page, head, names
        self.read()

    def ref(self, col, row, col2=None, row2=None):
        a = "%s%d" % (letter(col), row)
        return self.page.Range(a if col2 is None else "%s:%s%d" % (a, letter(col2), row2))

    def read(self):
        used = self.page.UsedRange
        got, top, left = used.Value2, int(used.Row), int(used.Column) - 1
        grid = got if isinstance(got, (tuple, list)) else ((got,),)
        rows = [(top + i, {left + j: v for j, v in enumerate(line) if not empty(v)}) for i, line in enumerate(grid)]
        rows = [r for r in rows if r[1]]
        if self.head_at >= len(rows):
            raise No("the sheet does not read the same in Excel")
        self.head, cells = rows[self.head_at]
        for i, name in enumerate(self.names):
            if not re.match(r"column [A-Z]+$", name) and not name.startswith(" ".join(str(cells.get(i, "")).split())):
                raise No("the column names do not read the same in Excel")
        total = [any(isinstance(v, str) and TOTAL.match(v.strip()) for v in c.values()) for _, c in rows[self.head_at + 1:]]
        self.data = [r for (r, _), t in zip(rows[self.head_at + 1:], total) if not t]
        self.totals = [r for (r, _), t in zip(rows[self.head_at + 1:], total) if t]
        self.wide = len(self.names)
        table = self.ref(0, self.head).ListObject
        self.table = table if table else None

    def together(self):
        if self.data and self.data[-1] - self.data[0] + 1 != len(self.data):
            raise No("there are empty rows or totals between its rows, so I can't tell what belongs together")

    def put(self, cell, value):
        if isinstance(value, str):
            day = re.match(r"(\d{4})-(\d\d)-(\d\d)$", value)
            above = self.page.Range("%s%d" % (letter(int(cell.Column) - 1), int(cell.Row) - 1)) if int(cell.Row) > self.head + 1 else cell
            like = above if isinstance(above.Value2, float) and re.search(r"[dy]", str(above.NumberFormat), re.I) else None
            if isinstance(cell.Value2, float) and re.search(r"[dy]", str(cell.NumberFormat), re.I):
                like = cell
            if day and like is not None:
                import datetime
                cell.NumberFormat = like.NumberFormat
                cell.Value2 = float((datetime.date(*map(int, day.groups())) - datetime.date(1899, 12, 30)).days)
                return
            cell.Value2 = "'" + value if value else None       # his text stays text: never a formula, never a date Excel makes of it
        else:
            if str(cell.NumberFormat) == "@":
                cell.NumberFormat = "General"
            cell.Value2 = float(value)

    def do(self, a):
        if len(self.data) != a["n"]:
            raise No("the rows do not read the same in Excel (%d, not %d)" % (len(self.data), a["n"]))
        getattr(self, "do_" + a["do"])(a)
        self.page.Application.Calculate()
        self.read()

    def do_add_row(self, a):
        last = self.data[-1]
        at = last + 1
        if self.table is not None:
            at = int(self.table.ListRows.Add().Range.Row)
        elif self.totals and self.totals[0] == at:
            sums = [(c, str(self.ref(c, at).Formula or "")) for c in range(self.wide)]
            self.page.Range("%d:%d" % (at, at)).Insert(-4121, 0)      # down, formats from the row above
            for c, f in sums:
                m = re.match(r"^=([A-Z]+)\((\$?[A-Z]{1,3}\$?\d+):(\$?[A-Z]{1,3}\$?)(\d+)\)$", f, re.I)
                if m and int(m.group(4)) == last:
                    self.ref(c, at + 1).Formula = "=%s(%s:%s%d)" % (m.group(1), m.group(2), m.group(3), at)
        for c in range(self.wide):
            here, above = self.ref(c, at), self.ref(c, last)
            if str(c) in a["values"]:
                if self.table is None and str(here.NumberFormat) == "General":
                    here.NumberFormat = above.NumberFormat
                self.put(here, a["values"][str(c)])
            elif bool(above.HasFormula) and not bool(here.HasFormula):
                here.FormulaR1C1 = above.FormulaR1C1              # what the row above works out, this one does too

    def do_set(self, a):
        cells = [self.ref(a["col"], self.data[i]) for i in a["rows"]]
        if any(bool(c.HasFormula) for c in cells):
            raise No("%s is worked out by a formula there, and I don't write over one" % self.names[a["col"]])
        for c, value in zip(cells, a["values"] if "values" in a else [a["value"]] * len(cells)):
            self.put(c, value)

    def do_delete(self, a):
        self.together()
        for i in sorted(a["rows"], reverse=True):
            row = self.data[i]
            if self.table is not None:
                self.table.ListRows.Item(row - int(self.table.HeaderRowRange.Row)).Delete()
            else:
                self.page.Range("%d:%d" % (row, row)).Delete()

    def do_sort(self, a):
        self.together()
        if bool(self.page.FilterMode):
            self.page.ShowAllData()
        area = self.ref(0, self.data[0], self.wide - 1, self.data[-1])
        s = self.page.Sort
        s.SortFields.Clear()
        s.SortFields.Add(self.ref(a["col"], self.data[0], a["col"], self.data[-1]), 0, 2 if a["down"] else 1)
        s.SetRange(area)
        s.Header, s.MatchCase, s.Orientation = 2, False, 1
        s.Apply()
        s.SortFields.Clear()

    def do_total(self, a):
        self.together()
        at = self.data[-1] + 1
        if self.table is not None:
            self.table.ShowTotals = True
            for c in range(self.wide):
                self.table.ListColumns.Item(c + 1).TotalsCalculation = 1 if c in a["cols"] else 0
            self.ref(a["label"], at).Value2 = "Total"             # a column has no label of its own in Excel's model
            return
        self.ref(a["label"], at).Value2 = "Total"
        for c in a["cols"]:
            cell = self.ref(c, at)
            cell.NumberFormat = self.ref(c, self.data[-1]).NumberFormat
            cell.Formula = "=SUM(%s%d:%s%d)" % (letter(c), self.data[0], letter(c), self.data[-1])
        self.ref(0, at, self.wide - 1, at).Font.Bold = True

    def do_column(self, a):
        new = self.wide
        if self.table is not None:
            self.table.ListColumns.Add()
        head, before = self.ref(new, self.head), self.ref(new - 1, self.head)
        if self.table is None:
            before.Copy()
            head.PasteSpecial(-4122)                                 # formats only
            self.page.Application.CutCopyMode = False
        self.names = self.names + [a["name"]]
        head.Value2 = "'" + a["name"]
        for row, value in zip(self.data, a["cells"]):
            cell = self.ref(new, row)
            if value is None:
                continue
            if not a["sign"]:
                self.put(cell, value)
                continue
            left, right = self.ref(a["left"], row), "%s%d" % (letter(a["right"]), row) if a["right"] >= 0 else repr(a["number"])
            if str(left.NumberFormat) not in ("@", "General"):
                cell.NumberFormat = left.NumberFormat
            cell.Formula = "=%s%d%s%s" % (letter(a["left"]), row, a["sign"], right)

    def do_drop(self, a):
        for c in a["cols"]:
            if self.table is not None:
                self.table.ListColumns.Item(c + 1).Delete()
            else:
                self.page.Range("%s:%s" % (letter(c), letter(c))).Delete()
        self.names = [n for i, n in enumerate(self.names) if i not in a["cols"]]

    def do_title(self, a):
        self.ref(a["col"], self.head).Value2 = "'" + a["name"]
        self.names = [a["name"] if i == a["col"] else n for i, n in enumerate(self.names)]

    def do_chart(self, a):
        page, book = self.page, self.page.Parent
        if a.get("table"):
            page = book.Worksheets.Add(None, book.Worksheets.Item(int(book.Worksheets.Count)))
            page.Name = free_name(book, "Chart")
            for r, line in enumerate(a["table"], 1):
                for c, v in enumerate(line):
                    page.Range("%s%d" % (letter(c), r)).Value2 = "'" + v if isinstance(v, str) else float(v)
            top, last, labels, cols, left = 1, len(a["table"]), 0, list(range(1, len(a["table"][0]))), len(a["table"][0])
            names = a["table"][0]
        else:
            self.together()
            top, last, labels, cols, left, names = self.head, self.data[-1], a["labels"], a["cols"], self.wide, self.names
        used = page.UsedRange
        left = max(left, int(used.Column) + int(used.Columns.Count) - 1)
        corner = page.Range("%s%d" % (letter(left + 1), top))
        chart = page.ChartObjects().Add(float(corner.Left), float(corner.Top), 480.0, 288.0).Chart
        chart.ChartType = {"bar": 51, "line": 65, "pie": 5}[a["kind"]]
        while int(chart.SeriesCollection().Count):
            chart.SeriesCollection(1).Delete()
        for c in cols:
            line = chart.SeriesCollection().NewSeries()
            line.Name = names[c]
            line.Values = page.Range("%s%d:%s%d" % (letter(c), top + 1, letter(c), last))
            line.XValues = page.Range("%s%d:%s%d" % (letter(labels), top + 1, letter(labels), last))
        chart.HasTitle = True
        chart.ChartTitle.Text = a["title"]
        chart.HasLegend = a["kind"] == "pie" or len(cols) > 1


def free_name(book, name):
    have = {str(book.Sheets.Item(i).Name).lower() for i in range(1, int(book.Sheets.Count) + 1)}
    return next(n for n in [name] + ["%s %d" % (name, i) for i in range(2, 99)] if n.lower() not in have)


def charts_in(path):
    with zipfile.ZipFile(path) as z:
        return len([n for n in z.namelist() if re.match(r"xl/charts/chart\d+\.xml$", n)])


def own_program(name):
    """An Excel or Word started for this and nothing else, with its process, and what ends it whatever happens."""
    try:
        import comtypes, comtypes.client
    except ImportError:
        own = os.environ.get("OPENFIST_PYTHON") or ""
        if not os.path.isfile(own) or os.environ.get("OPENFIST_SHEETS_AGAIN"):
            raise No("this PC's Python cannot reach Excel or Word")
        import subprocess
        sys.stdout.flush()
        sys.exit(subprocess.call([own, __file__], env=dict(os.environ, OPENFIST_SHEETS_AGAIN="1")))
    try:
        app = comtypes.client.CreateObject(name + ".Application", dynamic=True)
    except OSError:
        raise No("this PC has no %s to do it with" % name)
    if bool(app.Visible) or int((app.Workbooks if name == "Excel" else app.Documents).Count):
        raise No("%s gave me the one you are using, so I left it alone" % name)
    return app


def killer(hwnd):
    """Ends our own hidden Excel or Word when it hangs: a script's time limit ends the script, not a program started through COM."""
    import ctypes
    from ctypes import wintypes
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
    handle = ctypes.windll.kernel32.OpenProcess(0x0001 | 0x00100000, False, pid.value)

    def end():
        ctypes.windll.kernel32.TerminateProcess(wintypes.HANDLE(handle), 1)
        print("OPENFIST_SHEETS " + json.dumps({"why": "Excel or Word did not finish in time"}))
        sys.stdout.flush()
        os._exit(0)
    timer = threading.Timer(ASK["seconds"], end)
    timer.daemon = True
    timer.start()
    return timer


def workbook():
    app = own_program("Excel")
    timer = killer(app.Hwnd)
    book = None
    try:
        app.DisplayAlerts, app.ScreenUpdating, app.EnableEvents, app.AutomationSecurity = False, False, False, 3
        book = app.Workbooks.Open(ASK["temp"], 0, False, 5, "-")      # a password is refused, never asked for in a box nobody sees
        page = book.Worksheets.Item(ASK["sheet"])
        if bool(page.ProtectContents):
            raise No("the sheet %s is protected against changes" % ASK["sheet"])
        t = Page(page, ASK["head"], ASK["names"])
        for a in ASK["acts"]:
            t.do(a)
        for path, names, head, sheet, n in ASK.get("more") or []:
            other = app.Workbooks.Open(full(path), 0, True, 5, "-")
            try:
                o = Page(other.Worksheets.Item(sheet), head, names)
                if len(o.data) != n:
                    raise No("the rows of %s do not read the same in Excel" % path)
                o.together()
                at = t.data[-1] + 1
                for c, name in enumerate(t.names):
                    k = o.names.index(name)
                    src, dst = o.ref(k, o.data[0], k, o.data[-1]), t.ref(c, at, c, at + n - 1)
                    src.Copy(dst)
                    if dst.HasFormula is not False:
                        dst.Value2 = src.Value2
            finally:
                other.Close(False)
            t.read()
        app.CutCopyMode = False
        book.Save()
    finally:
        try:
            if book is not None:
                book.Close(False)
        finally:
            app.Quit()
            timer.cancel()
    return {"charts": charts_in(ASK["temp"])}


def document():
    app = own_program("Word")
    doc = timer = None
    try:
        app.DisplayAlerts, app.AutomationSecurity = 0, 3
        doc = app.Documents.Open(ASK["temp"], False, False, False, "-")
        timer = killer(doc.ActiveWindow.Hwnd)
        if int(doc.ProtectionType) != -1:
            raise No("it is protected against changes")
        if "find" in ASK:
            for story in doc.StoryRanges:
                while story is not None:
                    story.Find.ClearFormatting()
                    story.Find.Replacement.ClearFormatting()
                    story.Find.Execute(ASK["find"].replace("^", "^^"), False, ASK["whole"], False, False, False, True, 0, False, ASK["with"].replace("^", "^^"), 2)
                    story = story.NextStoryRange or None
        else:
            raw = str(doc.Content.Text or "")
            lead = "" if raw in ("", "\r") or raw.endswith("\r\r") else "\r"
            doc.Content.InsertAfter(lead + ASK["text"].replace("\r\n", "\n").replace("\n", "\r"))
        doc.Save()
    finally:
        try:
            if doc is not None:
                doc.Close(0)
        finally:
            app.Quit(0)
            if timer is not None:
                timer.cancel()
    return {}


# ------------------------------------------------------------------ the copy, the swap, the way back
def kept():
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "state")
    folder = os.path.join(base, "OpenFist", "earlier")
    os.makedirs(folder, exist_ok=True)
    return folder


def records():
    out = []
    for n in os.listdir(kept()):
        if n.endswith(".json"):
            try:
                with open(os.path.join(kept(), n), encoding="utf-8") as f:
                    out.append(dict(json.load(f), record=os.path.join(kept(), n)))
            except (OSError, ValueError):
                pass
    return sorted(out, key=lambda r: r["at"])


def same_file(a, b):
    return os.path.normcase(a) == os.path.normcase(b)


def swap(path, new, was):
    """*new* in the place of *path*, whose bytes (*was*) are kept first."""
    if is_open(path):
        raise No("it is open in another program now")
    if sha(path) != was:
        raise No("it was changed by something else in the meantime")
    stamp = "%d-%s" % (time.time() * 1000, was[:8])
    copy = os.path.join(kept(), stamp + os.path.splitext(path)[1])
    shutil.copy2(path, copy)
    if sha(copy) != was:
        raise No("I could not keep the earlier version")
    with open(os.path.join(kept(), stamp + ".json"), "w", encoding="utf-8") as f:
        json.dump({"path": path, "copy": copy, "at": time.time(), "was": was, "now": sha(new)}, f)
    os.replace(new, path)
    for r in records():                                          # OpenFist's own copies only, each named by its own record
        if time.time() - r["at"] > ASK["days"] * 86400 and same_file(os.path.dirname(r["copy"]), kept()):
            for p in (r["copy"], r["record"]):
                if os.path.exists(p):
                    os.remove(p)


def main():
    path = full(ASK["path"])
    if not os.path.isfile(path):
        raise No("there is no file " + path)
    if ASK["do"] == "undo":
        mine = [r for r in records() if same_file(r["path"], path) and os.path.isfile(r["copy"])]
        if not mine:
            raise No("I have no earlier version of it: I have not changed it in the last %d days" % ASK["days"])
        last = mine[-1]
        if sha(path) != last["now"] and not ASK.get("sure"):
            raise No("it was changed after I did, and going back would lose that. The version before my change is at " + last["copy"])
        if is_open(path):
            raise No("it is open in another program: close it there first")
        new = path + ".openfist-new"
        shutil.copy2(last["copy"], new)
        os.replace(new, path)
        if sha(path) != last["was"]:
            raise No("it does not read back as the earlier version, which is at " + last["copy"])
        for p in (last["copy"], last["record"]):
            os.remove(p)
        return {"back": time.strftime("%Y-%m-%d %H:%M", time.localtime(last["at"]))}
    temp = ASK["temp"] = full(ASK["temp"])
    if ASK["do"] == "drop":
        if os.path.isfile(temp):
            os.remove(temp)
        return {}
    to = full(ASK["to"]) if ASK.get("to") else ""
    if to and os.path.exists(to):
        raise No("%s is already there, and I write over nothing" % to)
    if ASK["do"] == "take":
        if to:
            os.rename(temp, to)
            return {"path": to}
        swap(path, temp, ASK["was"])
        return {"path": path}
    if not to and is_open(path):
        raise No("it is open in another program (Excel or Word?): close it there first, or ask me to change the one you have open")
    was = sha(path)
    if ASK["do"] == "look":
        return {"was": was}
    shutil.copyfile(path, temp)
    try:
        return dict(workbook() if ASK["do"] == "sheet" else document(), was=was, before=charts_in(path) if ASK["do"] == "sheet" else 0)
    except BaseException as e:
        if not (isinstance(e, SystemExit) and os.environ.get("OPENFIST_SHEETS_AGAIN") is None and e.code == 0):
            if os.path.isfile(temp):
                os.remove(temp)
        raise


try:
    said = main()
except No as e:
    said = {"why": str(e)}
except Exception as e:                                          # Excel and Word say no in exceptions of their own
    said = {"why": "%s: %s" % (type(e).__name__, " ".join(str(e).split())[:300])}
print("OPENFIST_SHEETS " + json.dumps(said))
'''
