"""rules-sync の自動テスト．

すべて一時ディレクトリを HOME とリポジトリに見立てて実行し，実環境の規約ファイルには触れない．
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CLI_PATH = PROJECT_ROOT / "bin" / "rules-sync"
INSTALL_PATH = PROJECT_ROOT / "install.sh"

EXIT_OK = 0
EXIT_DRIFT = 1
EXIT_ERROR = 2
SHA256_HEX_LENGTH = 64
PRIVATE_MODE = 0o600

SOURCE_TEXT = "## 共通規約\n\n- 絵文字を使わない．\n- 正規表現の例: \\1 \\g<0>\n"
UPDATED_SOURCE_TEXT = SOURCE_TEXT + "- 外部依存を追加しない．\n"
GLOBAL_SOURCE_TEXT = "## グローバル規約\n\n- 日本語で答える．\n"
HEADER = "# 固有の概要\n\n行末の空白  \n\tタブ\n\n".encode("utf-8")
FOOTER = "\n\n## 固有ルール\n末尾に改行なし".encode("utf-8")
END_MARKER = b"<!-- rules-sync:end -->"
EMPTY_BLOCK = b"<!-- rules-sync:start -->\n" + END_MARKER
REPO_FILES = ("CLAUDE.md", "AGENTS.md", "GEMINI.md", ".github/copilot-instructions.md")


def makeBlock(text: str, newline: bytes = b"\n") -> bytes:
  """期待するマーカーブロックを，実装とは独立に組み立てる．"""
  body = text.encode("utf-8")
  digest = hashlib.sha256(body).hexdigest().encode("ascii")
  start = b"<!-- rules-sync:start sha256=" + digest + b" -->"
  return start + newline + body.replace(b"\n", newline) + END_MARKER


def snapshotTree(root: Path) -> dict:
  """ファイルの内容，inode，更新時刻，権限を記録する．"""
  snapshot = {}
  for path in sorted(root.rglob("*")):
    info = path.lstat()
    content = path.read_bytes() if path.is_file() else None
    snapshot[str(path.relative_to(root))] = (content, info.st_ino, info.st_mtime_ns, info.st_mode)
  return snapshot


class RulesSyncTestCase(unittest.TestCase):
  """一時 HOME と一時リポジトリを用意する共通基盤．"""

  def setUp(self) -> None:
    temporary = tempfile.TemporaryDirectory()
    self.addCleanup(temporary.cleanup)
    self.base = Path(temporary.name).resolve()
    self.home = self.base / "home"
    self.repo = self.base / "repo"
    self.home.mkdir()
    self.repo.mkdir()
    # GIT_* を除き，実環境のリポジトリやグローバル設定の影響を受けないようにする
    self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    self.env.update(HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    # macOS 標準の Python は HOME の下にキャッシュを作るため，書き込みの検査に混ざらないよう止める
    self.env["PYTHONDONTWRITEBYTECODE"] = "1"
    subprocess.run(["git", "init", "-q", str(self.repo)], env=self.env, check=True)
    self.writeFile(self.repo / "rules/core.md", SOURCE_TEXT)
    self.writeFile(self.home / ".config/rules-sync/global-core.md", GLOBAL_SOURCE_TEXT)
    self.repoBackups = self.repo / ".git/devflow/backups"
    self.globalBackups = self.home / ".local/state/devflow/backups/rules-sync"

  def writeFile(self, path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)

  def runCli(self, *args: str, expected: int = EXIT_OK, cwd: Path | None = None):
    result = subprocess.run(
      [sys.executable, str(CLI_PATH), *args], cwd=cwd or self.repo, env=self.env,
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", check=False,
    )
    self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
    return result

  def checkJson(self, *args: str, expected: int = EXIT_OK) -> dict:
    return json.loads(self.runCli("check", "--json", *args, expected=expected).stdout)

  def getStates(self, report: dict) -> dict:
    return {item["path"]: item["state"] for item in report["targets"]}

  def writeRepoConfig(self, repoSection: dict) -> None:
    config = {"schemaVersion": 1, "repo": repoSection}
    self.writeFile(self.repo / ".rules-sync.json", json.dumps(config))


class DesignCaseTest(RulesSyncTestCase):
  """DESIGN.md 第8章の検証テストケース．"""

  def testPreservesSpecificContentAndCreatesBackup(self) -> None:
    """ケース1: 固有記述保護．"""
    originals = {}
    for name in ("CLAUDE.md", "AGENTS.md"):
      originals[name] = HEADER + makeBlock("古い規約\n") + FOOTER
      self.writeFile(self.repo / name, originals[name])
    self.runCli("sync", "--scope", "repo")
    backupDirs = list(self.repoBackups.iterdir())
    self.assertEqual(len(backupDirs), 1)
    for name, original in originals.items():
      self.assertEqual((self.repo / name).read_bytes(), HEADER + makeBlock(SOURCE_TEXT) + FOOTER)
      self.assertEqual((backupDirs[0] / name).read_bytes(), original)
    self.assertFalse(self.globalBackups.exists())

  def testDetectsSingleCharacterDrift(self) -> None:
    """ケース2: ドリフト検知．"""
    self.runCli("sync", "--scope", "repo")
    report = self.checkJson("--scope", "repo")
    self.assertEqual(report["status"], "ok")
    path = self.repo / "AGENTS.md"
    path.write_bytes(path.read_bytes().replace("使わない".encode("utf-8"), "使わぬい".encode("utf-8")))
    before = snapshotTree(self.base)
    report = self.checkJson("--scope", "repo", expected=EXIT_DRIFT)
    expectedStates = dict.fromkeys(REPO_FILES, "synced")
    expectedStates["AGENTS.md"] = "drifted"
    self.assertEqual(self.getStates(report), expectedStates)
    self.assertEqual(report["status"], "out_of_sync")
    self.assertEqual(snapshotTree(self.base), before)

  def testIsIdempotentAndSeparatesScopes(self) -> None:
    """ケース3: 冪等性・スコープ分離．"""
    for name in (".claude/CLAUDE.md", ".codex/AGENTS.md", ".gemini/GEMINI.md"):
      self.writeFile(self.home / name, HEADER + makeBlock("古い規約\n") + FOOTER)
    self.writeFile(self.repo / "CLAUDE.md", HEADER)
    homeBefore = snapshotTree(self.home)
    self.runCli("sync", "--scope", "repo")
    self.assertEqual(len(list(self.repoBackups.iterdir())), 1)
    repoBefore = snapshotTree(self.repo)
    self.runCli("sync", "--scope", "repo")
    self.assertEqual(snapshotTree(self.repo), repoBefore)
    self.assertEqual(snapshotTree(self.home), homeBefore)


class SyncTest(RulesSyncTestCase):
  """sync の安全性と境界条件．"""

  def testGlobalScopeLeavesRepoUntouched(self) -> None:
    original = HEADER + makeBlock("古い規約\n") + FOOTER
    self.writeFile(self.home / ".claude/CLAUDE.md", original)
    repoBefore = snapshotTree(self.repo)
    self.runCli("sync", "--scope", "global")
    self.assertEqual(snapshotTree(self.repo), repoBefore)
    synced = (self.home / ".claude/CLAUDE.md").read_bytes()
    self.assertEqual(synced, HEADER + makeBlock(GLOBAL_SOURCE_TEXT) + FOOTER)
    backupDir = next(self.globalBackups.iterdir())
    self.assertEqual((backupDir / ".claude/CLAUDE.md").read_bytes(), original)
    self.assertFalse((self.home / ".copilot").exists())
    homeBefore = snapshotTree(self.home)
    self.runCli("sync", "--scope", "global")
    self.assertEqual(snapshotTree(self.home), homeBefore)

  def testAllScopeUsesEachSource(self) -> None:
    self.runCli("sync", "--scope", "all")
    self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), makeBlock(SOURCE_TEXT) + b"\n")
    globalText = (self.home / ".claude/CLAUDE.md").read_bytes()
    self.assertEqual(globalText, makeBlock(GLOBAL_SOURCE_TEXT) + b"\n")
    report = self.checkJson("--scope", "all")
    self.assertEqual([item["scope"] for item in report["scopes"]], ["global", "repo"])
    self.assertEqual(report["rulesSha256"], report["scopes"][1]["rulesSha256"])
    self.assertNotEqual(report["scopes"][0]["rulesSha256"], report["scopes"][1]["rulesSha256"])
    (self.home / ".codex/AGENTS.md").unlink()
    self.checkJson("--scope", "repo")
    report = self.checkJson("--scope", "all", expected=EXIT_DRIFT)
    self.assertEqual([item["status"] for item in report["scopes"]], ["out_of_sync", "ok"])

  def testAppendsMarkerWithoutChangingOriginal(self) -> None:
    contents = {"CLAUDE.md": HEADER, "AGENTS.md": FOOTER, "GEMINI.md": b"a\r\nb"}
    for name, content in contents.items():
      self.writeFile(self.repo / name, content)
    self.runCli("sync")
    for name, content in contents.items():
      self.assertTrue((self.repo / name).read_bytes().startswith(content))
    expected = b"a\r\nb\r\n\r\n" + makeBlock(SOURCE_TEXT, b"\r\n") + b"\r\n"
    self.assertEqual((self.repo / "GEMINI.md").read_bytes(), expected)
    self.checkJson()

  def testPreservesCrlfBomAndInvalidUtf8OutsideMarkers(self) -> None:
    header = b"\xef\xbb\xbfhead\r\n\xff\xfe\r\n"
    footer = b"\r\ntail\r\n\r\n"
    self.writeFile(self.repo / "CLAUDE.md", header + makeBlock("old\n", b"\r\n") + footer)
    bomBlock = b"\xef\xbb\xbf" + EMPTY_BLOCK
    self.writeFile(self.repo / "AGENTS.md", bomBlock)
    self.runCli("sync")
    expected = header + makeBlock(SOURCE_TEXT, b"\r\n") + footer
    self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), expected)
    self.assertEqual((self.repo / "AGENTS.md").read_bytes(), b"\xef\xbb\xbf" + makeBlock(SOURCE_TEXT))
    self.checkJson()

  def testDryRunWritesNothing(self) -> None:
    self.writeFile(self.repo / "CLAUDE.md", HEADER)
    before = snapshotTree(self.base)
    output = self.runCli("sync", "--scope", "all", "--dry-run").stdout
    self.assertEqual(snapshotTree(self.base), before)
    self.assertIn("末尾へ追記（予定）: CLAUDE.md", output)
    self.assertIn("新規作成（予定）: AGENTS.md", output)

  def testRefusesBrokenMarkersWithoutPartialWrite(self) -> None:
    block = makeBlock("old\n")
    brokenContents = {
      "終了なし": block.replace(END_MARKER, b""),
      "開始なし": END_MARKER,
      "逆順": END_MARKER + b"\n" + block.replace(END_MARKER, b""),
      "重複": block + b"\n" + block,
      "書式不正": block.replace(b"sha256=", b"sha1="),
      "字下げ": b"  " + block,
    }
    for label, content in brokenContents.items():
      with self.subTest(label):
        self.writeFile(self.repo / "GEMINI.md", content)
        before = snapshotTree(self.base)
        self.runCli("sync", expected=EXIT_ERROR)
        self.runCli("sync", "--dry-run", expected=EXIT_ERROR)
        self.assertEqual(snapshotTree(self.base), before)
        report = self.checkJson("--targets", "gemini", expected=EXIT_DRIFT)
        self.assertEqual(self.getStates(report), {"GEMINI.md": "missing_marker"})

  def testKeepsSymlinkAndPermission(self) -> None:
    self.writeFile(self.repo / "AGENTS.md", HEADER)
    os.chmod(self.repo / "AGENTS.md", PRIVATE_MODE)
    (self.repo / "CLAUDE.md").symlink_to("AGENTS.md")
    self.runCli("sync")
    self.assertTrue((self.repo / "CLAUDE.md").is_symlink())
    self.assertEqual((self.repo / "AGENTS.md").read_bytes().count(END_MARKER), 1)
    self.assertEqual(stat.S_IMODE((self.repo / "AGENTS.md").stat().st_mode), PRIVATE_MODE)
    self.checkJson()

  def testRejectsRepoTargetsOutsideRepo(self) -> None:
    outside = self.home / ".claude/CLAUDE.md"
    self.writeFile(outside, HEADER)
    (self.repo / "CLAUDE.md").symlink_to(outside)
    before = snapshotTree(self.base)
    self.runCli("sync", expected=EXIT_ERROR)
    self.assertEqual(snapshotTree(self.base), before)
    (self.repo / "CLAUDE.md").unlink()
    for path in ("../home/.claude/CLAUDE.md", str(outside), ".git/hooks/pre-commit"):
      with self.subTest(path):
        self.writeRepoConfig({"targets": [{"name": "claude", "path": path}]})
        self.runCli("sync", expected=EXIT_ERROR)
    self.assertEqual(outside.read_bytes(), HEADER)

  def testBackupFailureLeavesTargetsUntouched(self) -> None:
    self.writeFile(self.repo / "CLAUDE.md", HEADER)
    self.writeFile(self.repo / ".git/devflow", "ディレクトリを作れなくする")
    before = snapshotTree(self.base)
    self.runCli("sync", expected=EXIT_ERROR)
    self.assertEqual(snapshotTree(self.base), before)

  def testConsecutiveUpdatesKeepSeparateBackups(self) -> None:
    self.runCli("sync")
    self.assertFalse(self.repoBackups.exists())
    for text in (UPDATED_SOURCE_TEXT, SOURCE_TEXT, UPDATED_SOURCE_TEXT):
      self.writeFile(self.repo / "rules/core.md", text)
      self.runCli("sync")
    self.assertEqual(len(list(self.repoBackups.iterdir())), 3)

  def testWorktreeBacksUpToItsOwnGitDir(self) -> None:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "add", "rules"], cwd=self.repo, env=self.env, check=True)
    subprocess.run(
      ["git", *identity, "commit", "-qm", "init"], cwd=self.repo, env=self.env, check=True
    )
    worktree = self.base / "worktree"
    subprocess.run(
      ["git", "worktree", "add", "-q", str(worktree)], cwd=self.repo, env=self.env, check=True
    )
    self.writeFile(worktree / "CLAUDE.md", HEADER)
    self.runCli("sync", cwd=worktree / "rules")
    self.assertEqual(len(list((self.repo / ".git/worktrees/worktree/devflow/backups").iterdir())), 1)
    self.assertFalse((self.repo / "CLAUDE.md").exists())


class CheckTest(RulesSyncTestCase):
  """check の JSON 契約と終了コード．"""

  def testReportsSchemaAndMissingStates(self) -> None:
    self.runCli("sync")
    (self.repo / "CLAUDE.md").unlink()
    self.writeFile(self.repo / "AGENTS.md", HEADER)
    report = self.checkJson(expected=EXIT_DRIFT)
    self.assertEqual(
      set(report), {"schemaVersion", "scope", "sourcePath", "rulesSha256", "status", "targets"}
    )
    self.assertEqual(report["schemaVersion"], 1)
    self.assertEqual(report["scope"], "repo")
    self.assertEqual(report["sourcePath"], str(self.repo / "rules/core.md"))
    self.assertEqual(len(report["rulesSha256"]), SHA256_HEX_LENGTH)
    self.assertEqual(
      report["targets"][0], {"path": "CLAUDE.md", "state": "missing_file", "actualSha256": None}
    )
    self.assertEqual(
      report["targets"][1], {"path": "AGENTS.md", "state": "missing_marker", "actualSha256": None}
    )
    self.assertEqual(report["targets"][2]["actualSha256"], report["rulesSha256"])

  def testEachStateAloneFails(self) -> None:
    contents = {"missing_marker": HEADER, "drifted": makeBlock("old\n"), "missing_file": None}
    for state, content in contents.items():
      with self.subTest(state):
        self.runCli("sync")
        path = self.repo / "GEMINI.md"
        path.unlink() if content is None else path.write_bytes(content)
        report = self.checkJson(expected=EXIT_DRIFT)
        self.assertEqual(self.getStates(report)["GEMINI.md"], state)
        self.runCli("check", expected=EXIT_DRIFT)

  def testDetectsMarkerHashMismatchAndExtraBlankLine(self) -> None:
    self.runCli("sync")
    path = self.repo / "CLAUDE.md"
    synced = path.read_bytes()
    digest = hashlib.sha256(SOURCE_TEXT.encode("utf-8")).hexdigest().encode("ascii")
    for content in (synced.replace(digest, b"0" * SHA256_HEX_LENGTH),
                    synced.replace(END_MARKER, b"\n" + END_MARKER)):
      path.write_bytes(content)
      self.checkJson(expected=EXIT_DRIFT)
      self.runCli("sync")
      self.assertEqual(path.read_bytes(), synced)

  def testErrorsUseExitTwoAndJson(self) -> None:
    (self.repo / "rules/core.md").unlink()
    (self.home / ".config/rules-sync/global-core.md").unlink()
    report = self.checkJson(expected=EXIT_ERROR)
    self.assertEqual((report["schemaVersion"], report["status"]), (1, "error"))
    self.assertIn("正本がありません", report["error"])
    self.runCli("check", expected=EXIT_ERROR, cwd=self.home)


class ConfigTest(RulesSyncTestCase):
  """正本の選択，対象定義，init，install.sh．"""

  def testRepoFallsBackToGlobalSource(self) -> None:
    (self.repo / "rules/core.md").unlink()
    self.runCli("sync")
    self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), makeBlock(GLOBAL_SOURCE_TEXT) + b"\n")
    self.writeRepoConfig({"source": "docs/missing.md"})
    self.runCli("check", expected=EXIT_ERROR)

  def testRejectsUnsafeSources(self) -> None:
    source = self.base / "source.md"
    for content in (b"\n \n", b"\xff\xfe", b"rule\n" + EMPTY_BLOCK):
      with self.subTest(content):
        self.writeFile(source, content)
        self.runCli("sync", "--source", str(source), expected=EXIT_ERROR)
    self.writeFile(self.repo / "CLAUDE.md", HEADER)
    self.runCli("sync", "--source", "CLAUDE.md", expected=EXIT_ERROR)
    self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), HEADER)

  def testTargetsOption(self) -> None:
    self.runCli("sync", "--targets", "claude,codex")
    self.assertTrue((self.repo / "AGENTS.md").exists())
    self.assertFalse((self.repo / "GEMINI.md").exists())
    self.assertEqual(len(self.checkJson("--targets", "claude")["targets"]), 1)
    for value in ("claude,unknown", "agy", ","):
      with self.subTest(value):
        self.runCli("check", "--targets", value, expected=EXIT_ERROR)

  def testConfiguredAgyAndAutoCopilot(self) -> None:
    self.writeRepoConfig({"targets": [{"name": "agy", "path": ".agents/rules.md"}]})
    config = {"schemaVersion": 1, "global": {"targets": [{"name": "agy", "path": "~/agy/rules.md"}]}}
    self.writeFile(self.home / ".config/rules-sync/targets.json", json.dumps(config))
    self.writeFile(self.home / ".copilot/copilot-instructions.md", HEADER)
    self.runCli("sync", "--scope", "all")
    for path in (self.repo / ".agents/rules.md", self.home / "agy/rules.md",
                 self.home / ".copilot/copilot-instructions.md"):
      self.assertIn(END_MARKER, path.read_bytes())

  def testRejectsInvalidConfig(self) -> None:
    configs = (
      "{", "[]", '{"schemaVersion": 2}', '{"schemaVersion": 1, "global": {}}',
      '{"schemaVersion": 1, "repo": {"targets": [{"name": "claude", "enabled": "yes"}]}}',
      '{"schemaVersion": 1, "repo": {"targets": [{"name": "a"}, {"name": "a"}]}}',
    )
    for text in configs:
      with self.subTest(text):
        self.writeFile(self.repo / ".rules-sync.json", text)
        self.runCli("check", expected=EXIT_ERROR)

  def testInitNeverOverwrites(self) -> None:
    (self.repo / "rules/core.md").unlink()
    self.runCli("init", "--scope", "repo")
    self.assertEqual((self.repo / "rules/core.md").read_text(encoding="utf-8"), GLOBAL_SOURCE_TEXT)
    self.runCli("init", "--scope", "global")
    globalSource = self.home / ".config/rules-sync/global-core.md"
    self.assertEqual(globalSource.read_text(encoding="utf-8"), GLOBAL_SOURCE_TEXT)
    before = snapshotTree(self.base)
    self.runCli("init", "--scope", "repo")
    self.runCli("init", "--scope", "global")
    self.assertEqual(snapshotTree(self.base), before)
    self.runCli("sync", "--scope", "all")
    self.checkJson("--scope", "all")

  def testInitWritesTemplateWithoutAnySource(self) -> None:
    (self.home / ".config/rules-sync/global-core.md").unlink()
    self.runCli("init", "--scope", "global")
    self.runCli("sync", "--scope", "global")
    self.checkJson("--scope", "global")

  def testInstallLinksIntoTemporaryHome(self) -> None:
    linkPath = self.home / ".local/bin/rules-sync"
    for _ in range(2):
      subprocess.run([str(INSTALL_PATH)], env=self.env, check=True, capture_output=True)
      self.assertEqual(linkPath.resolve(), CLI_PATH)
    result = subprocess.run(
      [str(linkPath), "sync"], cwd=self.repo, env=self.env, capture_output=True, check=False
    )
    self.assertEqual(result.returncode, EXIT_OK, result.stderr)
    linkPath.unlink()
    self.writeFile(linkPath, "別のコマンド")
    result = subprocess.run([str(INSTALL_PATH)], env=self.env, capture_output=True, check=False)
    self.assertEqual(result.returncode, 1)
    self.assertEqual(linkPath.read_text(encoding="utf-8"), "別のコマンド")


class StagedTest(RulesSyncTestCase):
  """check --staged がコミットされる内容だけを見ること．"""

  def setUp(self) -> None:
    super().setUp()
    self.runCli("sync")
    self.runGit("add", "-A")

  def runGit(self, *args: str) -> None:
    subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

  def testSeesIndexInsteadOfWorktree(self) -> None:
    path = self.repo / "AGENTS.md"
    synced = path.read_bytes()
    drifted = synced.replace("使わない".encode("utf-8"), "使う".encode("utf-8"))
    path.write_bytes(drifted)
    self.checkJson("--staged")
    self.checkJson(expected=EXIT_DRIFT)
    self.runGit("add", "AGENTS.md")
    path.write_bytes(synced)
    self.checkJson()
    before = snapshotTree(self.base)
    report = self.checkJson("--staged", expected=EXIT_DRIFT)
    self.assertEqual(self.getStates(report)["AGENTS.md"], "drifted")
    self.assertEqual(snapshotTree(self.base), before)

  def testReportsUnstagedAndDeletedTargets(self) -> None:
    self.runGit("rm", "-q", "--cached", "CLAUDE.md")
    report = self.checkJson("--staged", expected=EXIT_DRIFT)
    self.assertEqual(report["targets"][0]["state"], "missing_file")
    self.assertIn("git add", report["targets"][0]["detail"])
    (self.repo / "CLAUDE.md").unlink()
    report = self.checkJson("--staged", expected=EXIT_DRIFT)
    self.assertNotIn("detail", report["targets"][0])

  def testRequiresStagedSourceAndConfig(self) -> None:
    self.writeRepoConfig({"targets": [{"name": "gemini", "enabled": False}]})
    self.assertIn("git add", self.checkJson("--staged", expected=EXIT_ERROR)["error"])
    self.runGit("add", ".rules-sync.json")
    self.assertNotIn("GEMINI.md", self.getStates(self.checkJson("--staged")))
    self.runGit("rm", "-q", "--cached", "rules/core.md")
    self.assertIn("git add", self.checkJson("--staged", expected=EXIT_ERROR)["error"])

  def testUsesStagedSource(self) -> None:
    self.writeFile(self.repo / "rules/core.md", UPDATED_SOURCE_TEXT)
    self.checkJson("--staged")
    self.runGit("add", "rules/core.md")
    report = self.checkJson("--staged", expected=EXIT_DRIFT)
    self.assertEqual({item["reason"] for item in report["targets"]}, {"outdated"})

  def testFollowsStagedSymlinks(self) -> None:
    path = self.repo / "CLAUDE.md"
    path.unlink()
    path.symlink_to("AGENTS.md")
    self.runGit("add", "CLAUDE.md")
    self.checkJson("--staged")
    for link in ("../outside.md", str(self.home / "outside.md"), "CLAUDE.md"):
      with self.subTest(link):
        path.unlink()
        path.symlink_to(link)
        self.runGit("add", "CLAUDE.md")
        self.checkJson("--staged", expected=EXIT_ERROR)

  def testRejectsConflictsAndOtherScopes(self) -> None:
    for scope in ("global", "all"):
      self.checkJson("--staged", "--scope", scope, expected=EXIT_ERROR)
    objectId = subprocess.run(
      ["git", "hash-object", "-w", "CLAUDE.md"], cwd=self.repo, env=self.env, check=True,
      stdout=subprocess.PIPE, encoding="ascii",
    ).stdout.strip()
    entries = "0 " + "0" * len(objectId) + "\tCLAUDE.md\n"
    entries += "".join(f"100644 {objectId} {stage}\tCLAUDE.md\n" for stage in (2, 3))
    subprocess.run(
      ["git", "update-index", "--index-info"], cwd=self.repo, env=self.env, check=True,
      input=entries, encoding="utf-8",
    )
    self.assertIn("コンフリクト", self.checkJson("--staged", expected=EXIT_ERROR)["error"])


class WriteSafetyTest(RulesSyncTestCase):
  """書き込み失敗時に，部分更新を避けて状況を伝えること．"""

  def runWithPatch(self, patch: str) -> subprocess.CompletedProcess:
    """標準ライブラリの一部を差し替えた別プロセスで sync を実行する．"""
    # Python 3.9 の pathlib は読み込み時に os の関数を取り込むため，差し替えより先に読み込む
    script = f"import os, pathlib, runpy, sys\n{patch}\nsys.argv = ['rules-sync', 'sync']\n"
    script += f"runpy.run_path({str(CLI_PATH)!r}, run_name='__main__')\n"
    return subprocess.run(
      [sys.executable, "-c", script], cwd=self.repo, env=self.env,
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", check=False,
    )

  def readTargets(self) -> dict:
    return {name: (self.repo / name).read_bytes() for name in REPO_FILES if (self.repo / name).exists()}

  def assertNoTempFiles(self) -> None:
    self.assertEqual(list(self.repo.rglob("*.tmp")), [])

  def testUnwritableDirectoryLeavesAllTargetsUntouched(self) -> None:
    self.runCli("sync")
    self.writeFile(self.repo / "rules/core.md", UPDATED_SOURCE_TEXT)
    before = self.readTargets()
    # root では権限が無視されるため，書き込みの失敗を差し替えで再現する
    patch = (
      "original = os.open\n"
      "def failOpen(path, *args, **kwargs):\n"
      "  if '.copilot-instructions.md.' in str(path): raise PermissionError(13, 'denied', str(path))\n"
      "  return original(path, *args, **kwargs)\n"
      "os.open = failOpen"
    )
    result = self.runWithPatch(patch)
    self.assertEqual(result.returncode, EXIT_ERROR, result.stderr)
    self.assertIn("どのファイルも変更していません", result.stderr)
    self.assertEqual(self.readTargets(), before)
    self.assertNoTempFiles()

  def testRemovesNewDirectoriesWhenPreparationFails(self) -> None:
    result = self.runWithPatch("def failSync(handle): raise OSError(28, 'full')\nos.fsync = failSync")
    self.assertEqual(result.returncode, EXIT_ERROR, result.stderr)
    self.assertEqual(self.readTargets(), {})
    self.assertFalse((self.repo / ".github").exists())
    self.assertNoTempFiles()

  def testReportsAlreadyReplacedFiles(self) -> None:
    self.runCli("sync")
    self.writeFile(self.repo / "rules/core.md", UPDATED_SOURCE_TEXT)
    patch = (
      "original = os.replace\n"
      "def failReplace(source, destination):\n"
      "  if str(destination).endswith('AGENTS.md'): raise OSError(5, 'io')\n"
      "  original(source, destination)\n"
      "os.replace = failReplace"
    )
    result = self.runWithPatch(patch)
    self.assertEqual(result.returncode, EXIT_ERROR, result.stderr)
    self.assertIn(f"  {self.repo / 'CLAUDE.md'}", result.stderr)
    self.assertNotIn(str(self.repo / "GEMINI.md"), result.stderr)
    self.assertIn("バックアップ: ", result.stdout)
    self.assertNoTempFiles()

  def testDetectsConcurrentEdit(self) -> None:
    self.runCli("sync")
    self.writeFile(self.repo / "rules/core.md", UPDATED_SOURCE_TEXT)
    before = self.readTargets()
    patch = (
      "original = os.fsync\n"
      "def editDuringSync(handle):\n"
      "  original(handle)\n"
      "  open('GEMINI.md', 'wb').write(b'edited')\n"
      "os.fsync = editDuringSync"
    )
    result = self.runWithPatch(patch)
    self.assertEqual(result.returncode, EXIT_ERROR, result.stderr)
    self.assertEqual(self.readTargets(), {**before, "GEMINI.md": b"edited"})
    self.assertNoTempFiles()


class DriftReasonTest(RulesSyncTestCase):
  """ドリフトの原因の判別と，手編集を上書きするときの警告．"""

  def testDistinguishesReasons(self) -> None:
    synced = makeBlock(SOURCE_TEXT)
    contents = {
      "CLAUDE.md": makeBlock("古い規約\n"),
      "AGENTS.md": synced.replace("使わない".encode("utf-8"), "使う".encode("utf-8")),
      "GEMINI.md": EMPTY_BLOCK,
    }
    for name, content in contents.items():
      self.writeFile(self.repo / name, content)
    report = self.checkJson("--targets", "claude,codex,gemini", expected=EXIT_DRIFT)
    self.assertEqual([item["state"] for item in report["targets"]], ["drifted"] * 3)
    self.assertEqual(
      [item["reason"] for item in report["targets"]], ["outdated", "edited", "unsynced"]
    )
    warnings = self.runCli("sync", "--dry-run").stderr
    self.assertIn("警告: AGENTS.md: マーカー内の手編集", warnings)
    self.assertNotIn("CLAUDE.md", warnings)
    self.assertNotIn("GEMINI.md", warnings)
    self.runCli("sync")
    self.assertNotIn("reason", self.runCli("check", "--json").stdout)

  def testDiffShowsChangesWithoutWriting(self) -> None:
    self.runCli("sync")
    path = self.repo / "AGENTS.md"
    path.write_bytes(path.read_bytes().replace("使わない".encode("utf-8"), "使う".encode("utf-8")))
    before = snapshotTree(self.base)
    for args, code in ((("check", "--diff"), EXIT_DRIFT), (("sync", "--dry-run", "--diff"), EXIT_OK)):
      output = self.runCli(*args, expected=code).stdout
      self.assertIn("\n-- 絵文字を使う．\n+- 絵文字を使わない．\n", output)
    self.assertEqual(snapshotTree(self.base), before)
    self.runCli("check", "--json", "--diff", expected=EXIT_ERROR)


class AdoptTest(RulesSyncTestCase):
  """既存の文章をマーカーで囲む移行と，重複の警告．"""

  def testWrapsExistingTextOnly(self) -> None:
    source = SOURCE_TEXT.encode("utf-8")
    crlfSource = source.replace(b"\n", b"\r\n")
    cases = {
      "前後に固有記述": (HEADER + source + FOOTER, HEADER + makeBlock(SOURCE_TEXT) + b"\n" + FOOTER),
      "全文が一致": (source, makeBlock(SOURCE_TEXT) + b"\n"),
      "末尾改行なし": (HEADER + source.rstrip(b"\n"), HEADER + makeBlock(SOURCE_TEXT)),
      "CRLF": (b"a\r\n" + crlfSource + b"b", b"a\r\n" + makeBlock(SOURCE_TEXT, b"\r\n") + b"\r\nb"),
      "BOM": (b"\xef\xbb\xbf" + source, b"\xef\xbb\xbf" + makeBlock(SOURCE_TEXT) + b"\n"),
    }
    for label, (original, expected) in cases.items():
      with self.subTest(label):
        self.writeFile(self.repo / "CLAUDE.md", original)
        result = self.runCli("sync", "--targets", "claude", "--adopt")
        self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), expected)
        self.assertEqual(result.stderr, "")
        self.checkJson("--targets", "claude")

  def testFallsBackToAppendWithWarning(self) -> None:
    source = SOURCE_TEXT.encode("utf-8")
    for label, original in {"一致なし": HEADER, "複数一致": source + b"\n" + source,
                            "行の途中": b"x" + source}.items():
      with self.subTest(label):
        self.writeFile(self.repo / "CLAUDE.md", original)
        result = self.runCli("sync", "--targets", "claude", "--adopt")
        self.assertIn("末尾へ追記します", result.stderr)
        expected = original + b"\n" + makeBlock(SOURCE_TEXT) + b"\n"
        self.assertEqual((self.repo / "CLAUDE.md").read_bytes(), expected)

  def testWarnsAboutDuplicatesWithoutAdopt(self) -> None:
    self.writeFile(self.repo / "CLAUDE.md", SOURCE_TEXT)
    self.assertIn("--adopt", self.runCli("sync", "--dry-run").stderr)
    self.runCli("sync")
    self.assertIn("外側を削除", self.runCli("sync").stderr)


if __name__ == "__main__":
  unittest.main()
