"""Desktop model configuration, connection tests and safe embedding switching."""

from threading import Event

from PySide6.QtCore import QThreadPool, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from ragdb.application.embedding_rebuild import EmbeddingRebuildCancelled
from ragdb.application.model_settings import ModelSettingsService, chat_credential_name
from ragdb.config import load_settings
from ragdb.desktop.components import PageShell
from ragdb.desktop.workers import BackgroundTask
from ragdb.infrastructure.database.repository import embedding_profile_fingerprint
from ragdb.infrastructure.embeddings.openai_compatible import EmbeddingConnectionError


def label(text):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


def model_caption(settings):
    if settings.provider == "ollama":
        return f"本地 Ollama · {settings.ollama_model}"
    name = settings.local_model if settings.provider == "local" else settings.cloud_model
    return f"{'本地' if settings.provider == 'local' else '云端'} · {name}"


class ModelForm(QFrame):
    changed = Signal()

    def __init__(self, section, settings, sources):
        super().__init__()
        self.section, self.base, self.sources = section, settings, sources
        self.setProperty("card", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        title = label("问答与生成" if section == "chat" else "嵌入模型")
        title.setProperty("resultTitle", True)
        layout.addWidget(title)
        purpose = label("回答问题、生成摘要和学习产物。先测试连接，确认可用后再保存。"
                        if section == "chat" else "将资料和查询转换为向量。切换前请测试连接，重建完成后新模型生效。")
        purpose.setProperty("muted", True)
        layout.addWidget(purpose)
        self.active = label("")
        layout.addWidget(self.active)
        self.override_note = label("")
        self.override_note.setProperty("muted", True)
        layout.addWidget(self.override_note)
        self.fields = {}
        self.provider = QComboBox()
        self.provider.addItem("本地 Ollama" if section == "chat" else "本地 Sentence Transformers", "local")
        if section == "embedding":
            self.provider.addItem("本地 Ollama", "ollama")
        self.provider.addItem("云端 / OpenAI 兼容", "cloud")
        self.fields["provider"] = self.provider
        form = QFormLayout()
        self._row(form, "服务类型", "provider")
        layout.addLayout(form)
        self.local_panel, self.cloud_panel = QWidget(), QWidget()
        local, cloud = QFormLayout(self.local_panel), QFormLayout(self.cloud_panel)
        local.setContentsMargins(0, 0, 0, 0)
        cloud.setContentsMargins(0, 0, 0, 0)
        self.local_model = QComboBox()
        self.local_model.setEditable(True)
        self.fields["local_model"] = self.local_model
        self._row(local, "模型名称" if section == "chat" else "模型名或路径", "local_model")
        if section == "chat":
            self._text(local, "local_base_url", "服务地址")
            self._number(local, "local_timeout_seconds", "超时秒数")
        else:
            local.addRow(label("可填写 Hugging Face 模型名或本地模型目录。首次测试可能下载模型。"))
            self.ollama_panel = QWidget()
            ollama = QFormLayout(self.ollama_panel)
            ollama.setContentsMargins(0, 0, 0, 0)
            self.ollama_model = QComboBox()
            self.ollama_model.setEditable(True)
            self.fields["ollama_model"] = self.ollama_model
            self._row(ollama, "模型名称", "ollama_model")
            self._text(ollama, "ollama_base_url", "服务地址")
            self._number(ollama, "ollama_timeout_seconds", "超时秒数")
            ollama.addRow(label("请先在 Ollama 安装嵌入模型；可刷新已安装模型列表。"))
        self._text(cloud, "cloud_model", "模型名称")
        self._text(cloud, "cloud_base_url", "服务地址")
        self._number(cloud, "cloud_timeout_seconds", "超时秒数")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("已保存的密钥可留空，更换服务时需重新填写")
        self.fields["cloud_api_key"] = self.key
        self._row(cloud, "API 密钥", "cloud_api_key")
        self.clear_key = QPushButton("清除已保存密钥")
        self.clear_key.setProperty("danger", True)
        cloud.addRow(self.clear_key)
        cloud.addRow(label("密钥保存在系统凭据库。测试只发送固定短文本，可能计费。"
                           + ("实际问答会发送问题、历史和相关原文。" if section == "chat"
                              else "导入和重建会发送资料片段，检索会发送查询文本。")))
        if section == "embedding":
            cloud.addRow(label("请填写支持 OpenAI 兼容 /embeddings 接口的嵌入模型；聊天模型不能用于向量化。地址可填 API 基础地址或完整 /embeddings 地址。"))
        layout.addWidget(self.local_panel)
        if section == "embedding":
            layout.addWidget(self.ollama_panel)
        layout.addWidget(self.cloud_panel)
        if section == "embedding":
            batch_form = QFormLayout()
            batch = QSpinBox()
            batch.setRange(1, max(4096, settings.batch_size))
            self.fields["batch_size"] = batch
            self._row(batch_form, "每批片段数", "batch_size", optional=True)
            layout.addLayout(batch_form)
        self.note = label("")
        self.note.setVisible(section == "embedding")
        layout.addWidget(self.note)
        actions = QHBoxLayout()
        self.refresh_models = QPushButton("刷新 Ollama 模型")
        self.test = QPushButton("测试连接")
        self.apply = QPushButton("保存并应用" if section == "chat" else "重建并切换")
        self.apply.setProperty("primary", True)
        actions.addWidget(self.refresh_models)
        actions.addStretch()
        actions.addWidget(self.test)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        self.reset(settings, sources)
        for name, widget in self.fields.items():
            widget.setObjectName(f"{section}_{name}")
            if isinstance(widget, QComboBox):
                widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                widget.setMinimumContentsLength(8)
                widget.currentTextChanged.connect(self._changed)
            elif isinstance(widget, QLineEdit):
                widget.textChanged.connect(self._changed)
            else:
                widget.valueChanged.connect(self._changed)

    def _row(self, layout, caption, name, *, optional=False):
        field = self.fields[name]
        requirement = "可选" if optional else "必填"
        text = f"{caption}（{requirement}）"
        label_widget = QLabel(text)
        label_widget.setMinimumWidth(label_widget.fontMetrics().horizontalAdvance("模型名或路径（必填）"))
        label_widget.setBuddy(field)
        group = "问答与生成" if self.section == "chat" else "嵌入模型"
        field.setAccessibleName(f"{group} {text}")
        layout.addRow(label_widget, field)

    def _text(self, layout, name, caption):
        self.fields[name] = QLineEdit()
        self._row(layout, caption, name)

    def _number(self, layout, name, caption):
        widget = QDoubleSpinBox()
        widget.setRange(0.1, max(86400, getattr(self.base, name)))
        widget.setDecimals(1)
        self.fields[name] = widget
        self._row(layout, caption, name, optional=True)

    def reset(self, settings, sources):
        self.base, self.sources = settings, sources
        for name, widget in self.fields.items():
            widget.blockSignals(True)
            if name == "cloud_api_key":
                widget.clear()
            elif name == "provider":
                widget.setCurrentIndex(widget.findData(settings.provider))
            elif name in {"local_model", "ollama_model"}:
                widget.setCurrentText(getattr(settings, name))
            elif isinstance(widget, QLineEdit):
                widget.setText(getattr(settings, name))
            else:
                widget.setValue(getattr(settings, name))
            widget.blockSignals(False)
        self.update_controls()

    def update_controls(self):
        provider = self.provider.currentData()
        local = provider == "local"
        ollama = provider == "ollama"
        self.local_panel.setVisible(local)
        if self.section == "embedding":
            self.ollama_panel.setVisible(ollama)
        self.cloud_panel.setVisible(provider == "cloud")
        self.refresh_models.setVisible((self.section == "chat" and local) or ollama)
        model_field = "ollama_model" if ollama else "local_model"
        self.refresh_models.setEnabled((ollama or self.section == "chat" and local) and model_field not in self.sources)
        for name, widget in self.fields.items():
            widget.setEnabled(name not in self.sources)
            widget.setToolTip(self.sources.get(name, ""))
        if "cloud_api_key" in self.sources:
            self.fields["cloud_base_url"].setEnabled(False)
            self.fields["cloud_base_url"].setToolTip("请在外部配置中一起修改云端服务地址和密钥。")
        self.clear_key.setEnabled("cloud_api_key" not in self.sources)
        self.override_note.setText("外部配置优先，相应字段已锁定：\n" + "\n".join(self.sources.values()) if self.sources else "")
        self.override_note.setVisible(bool(self.sources))

    def _changed(self, *_):
        self.update_controls()
        self.changed.emit()

    def draft(self):
        values = self.base.model_dump(exclude={"cloud_api_key"})
        selected = self.provider.currentData()
        for name, widget in self.fields.items():
            if name == "cloud_api_key":
                continue
            if name not in {"provider", "batch_size"} and not name.startswith(selected + "_"):
                continue
            if name == "provider":
                values[name] = selected
            elif name in {"local_model", "ollama_model"}:
                values[name] = widget.currentText().strip()
            elif isinstance(widget, QLineEdit):
                values[name] = widget.text().strip()
            else:
                values[name] = widget.value()
        return type(self.base).model_validate(values)


class ModelSettingsPage(PageShell):
    stack_compact_actions = False
    progress_received = Signal(object)
    busy_changed = Signal(bool)

    def __init__(self, runtime, service=None):
        super().__init__("模型设置", "配置本地或云端模型，并在切换前验证连接。")
        self.runtime = runtime
        self.service = service or ModelSettingsService(runtime.config_path)
        self._task = None
        self._action = None
        self._cancel = Event()
        self._collection_count = self._count_collections()
        self.active_embedding = runtime.active_embedding_settings()
        settings = load_settings(self.service.config_path, self.service.env_file)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        self.chat = ModelForm("chat", settings.chat, self.service.field_sources("chat"))
        self.embedding = ModelForm("embedding", settings.embedding, self.service.field_sources("embedding"))
        for form in (self.chat, self.embedding):
            layout.addWidget(form)
            form.test.clicked.connect(lambda _=False, f=form: self.test_connection(f))
            form.clear_key.clicked.connect(lambda _=False, f=form: self.clear_credential(f))
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.set_content(scroll)
        self.refresh = QPushButton("重新加载")
        self.refresh.setProperty("wetPaintDisabled", True)
        self.actions.addWidget(self.refresh)
        self.feedback = label(getattr(runtime, "configuration_warning", None) or "设置仅在保存或重建成功后生效。")
        self.layout().addWidget(self.feedback)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.layout().addWidget(self.progress)
        self.cancel = QPushButton("取消重建")
        self.cancel.setVisible(False)
        self.layout().addWidget(self.cancel)
        self.cancel.clicked.connect(self.cancel_rebuild)
        self.refresh.clicked.connect(self.reload)
        self.chat.refresh_models.clicked.connect(self.ollama_models)
        self.embedding.refresh_models.clicked.connect(lambda: self.ollama_models(self.embedding))
        self.chat.apply.clicked.connect(self.save_chat)
        self.embedding.apply.clicked.connect(self.rebuild)
        self.embedding.changed.connect(self.update_summary)
        self.progress_received.connect(self.show_progress)
        self.update_summary()

    @property
    def busy(self):
        return self._task is not None

    def _count_collections(self):
        try:
            return self.runtime.collections.count()
        except Exception:
            return None

    def showEvent(self, event):
        super().showEvent(event)
        self._collection_count = self._count_collections()
        self.update_summary()

    def update_summary(self):
        self.chat.active.setText("当前生效：" + model_caption(self.runtime.settings.chat))
        self.embedding.active.setText("当前生效：" + model_caption(self.active_embedding))
        candidate = self.embedding.draft()
        changed = embedding_profile_fingerprint(candidate) != embedding_profile_fingerprint(self.active_embedding)
        key_changed = candidate.provider == "cloud" and bool(self.embedding.key.text().strip())
        count = self._collection_count
        scope = f"{count} 个集合" if count is not None else "所有集合"
        self.embedding.note.setText(
            f"待应用：{model_caption(candidate)}。需要重建 {scope}，完成前继续使用旧索引。"
            if changed else "仅更新 API Key：验证成功后保存，现有向量索引保持不变。" if key_changed else "配置与当前生效模型一致。"
        )
        self.embedding.apply.setText("保存密钥" if not changed and key_changed else "重建并切换")
        self.embedding.apply.setEnabled(changed or key_changed)

    def snapshot(self, form):
        try:
            draft = form.draft()
            self.service.validate_candidate(draft, require_key=False)
            key = form.key.text().strip() if draft.provider == "cloud" else ""
            return draft, key or None
        except ValueError:
            self.feedback.setText("请检查模型名称、HTTP(S) 服务地址和数值字段；服务地址不能包含密码或查询参数。")
            return None

    def confirm(self, title, text):
        return QMessageBox.question(self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def _run(self, action, function, success, failure):
        if self.busy:
            return False
        self._action, self._success = action, success
        self._cancel.clear()
        for widget in (self.chat, self.embedding, self.refresh):
            widget.setEnabled(False)
        self.feedback.setText("正在重建：导入和删除操作暂时暂停。" if action == "rebuild" else "处理中…")
        self.progress.setVisible(action == "rebuild")
        self.progress.setRange(0, 0)
        self.cancel.setVisible(action == "rebuild")
        self.cancel.setEnabled(True)

        def safe_call():
            try:
                return function()
            except EmbeddingRebuildCancelled:
                raise RuntimeError("重建已取消，旧索引继续生效。") from None
            except EmbeddingConnectionError as error:
                raise RuntimeError(f"{failure}\n{error}") from None
            except Exception:
                # Provider exceptions can contain response bodies, URLs or API keys.
                raise RuntimeError(failure) from None

        task = BackgroundTask(action, safe_call)
        self._task = task
        self.busy_changed.emit(True)
        task.signals.succeeded.connect(self._succeeded)
        task.signals.failed.connect(self._failed)
        task.signals.finished.connect(self._finished)
        QThreadPool.globalInstance().start(task)
        return True

    @Slot(object, object)
    def _succeeded(self, _token, result):
        self._success(result)

    @Slot(object, str)
    def _failed(self, _token, message):
        self.feedback.setText(message)
        self.progress.setVisible(False)

    @Slot(object)
    def _finished(self, _token):
        self._task = None
        self._action = None
        self._success = None
        self.busy_changed.emit(False)
        for widget in (self.chat, self.embedding, self.refresh):
            widget.setEnabled(True)
        for form in (self.chat, self.embedding):
            # Connection tests and failed saves must retain the unsaved draft.
            # Successful save/rebuild/reload handlers clear it via reset().
            form.update_controls()
        self.cancel.setVisible(False)
        self.update_summary()

    def test_connection(self, form):
        if self.busy:
            return
        snapshot = self.snapshot(form)
        if snapshot is None:
            return
        draft, key = snapshot
        if draft.provider == "cloud" and not self.confirm("测试云端连接", "将向配置的服务发送固定短文本，不发送知识库资料；服务可能计费。是否继续？"):
            return
        def test():
            candidate = self.service.prepare(form.section, draft, key)
            self._check_confirmed_target(draft, candidate)
            (self.service.test_chat if form.section == "chat" else self.service.test_embedding)(candidate)
        self._run("test", test, lambda _: self.feedback.setText("连接测试成功，尚未更改生效配置。"),
                  "连接测试失败。请检查服务是否启动、地址、模型名称及 API Key；本地模型首次加载可能需要网络。")

    def ollama_models(self, form=None):
        form = form if isinstance(form, ModelForm) else self.chat
        if self.busy:
            return
        draft = form.draft()
        base_url = draft.ollama_base_url if form.section == "embedding" else draft.local_base_url
        timeout = draft.ollama_timeout_seconds if form.section == "embedding" else draft.local_timeout_seconds
        try:
            self.service.validate_endpoint(base_url)
        except ValueError:
            self.feedback.setText("请填写有效的 Ollama 服务地址，例如 http://127.0.0.1:11434。")
            return
        self._run("models", lambda: self.service.ollama_models(base_url, timeout),
                  lambda names: self._show_models(form, names), "无法读取 Ollama 模型列表。请检查服务地址，并确认 Ollama 已启动。")

    def _show_models(self, form, names):
        widget = form.ollama_model if form.section == "embedding" else form.local_model
        selected = widget.currentText()
        widget.clear()
        widget.addItems(names)
        widget.setCurrentText(selected)
        self.feedback.setText(f"发现 {len(names)} 个已安装模型；也可手动输入模型名称。")

    def save_chat(self):
        snapshot = self.snapshot(self.chat)
        if snapshot is None:
            return
        draft, key = snapshot
        def save():
            candidate = self.service.prepare("chat", draft, key)
            loaded = self.service.save_chat(candidate, key)
            self.runtime.settings.chat = loaded.chat
            return loaded.chat
        def saved(settings):
            self.chat.reset(settings, self.service.field_sources("chat"))
            self.feedback.setText("问答与生成配置已保存，下次请求立即使用新模型。")
        self._run("save", save, saved, "保存失败。请检查配置文件权限、系统凭据库和 API Key 后重试。")

    def rebuild(self):
        if self.busy:
            return
        snapshot = self.snapshot(self.embedding)
        if snapshot is None:
            return
        draft, key = snapshot
        if embedding_profile_fingerprint(draft) == embedding_profile_fingerprint(self.active_embedding):
            if draft.provider != "cloud" or key is None:
                return
            if not self.confirm("更新嵌入模型密钥", "将发送固定短文本验证新密钥；成功后保存，不重建索引。是否继续？"):
                return
            def save_key():
                candidate = self.service.prepare("embedding", draft, key)
                self._check_confirmed_target(draft, candidate)
                self.runtime.update_embedding_credential(candidate)
            def key_saved(_):
                self.embedding.reset(self.active_embedding, self.service.field_sources("embedding"))
                self.feedback.setText("嵌入模型密钥已验证并保存，现有索引保持不变。")
            self._run("embedding_key", save_key, key_saved, "密钥保存失败，原配置保持不变。请检查 API Key、服务连接和系统凭据库。")
            return
        count = self._count_collections()
        if count is None:
            self.feedback.setText("无法确认重建范围，请在任务与诊断中检查数据库后重试。")
            return
        if not self.confirm("重建并切换嵌入模型", f"将重建 {count} 个集合，期间暂停导入和删除。完成后切换；失败或取消时继续使用旧索引。\n"
                            + ("所有当前资料切片将发送给配置的云端嵌入服务，可能计费。" if draft.provider == "cloud" else "本地模型首次加载可能需要下载。" if draft.provider == "local" else "Ollama 服务须已启动，且嵌入模型须已安装。") + "\n是否继续？"):
            return
        def rebuild():
            candidate = self.service.prepare("embedding", draft, key)
            self._check_confirmed_target(draft, candidate)
            return self.runtime.rebuild_embeddings(candidate, on_progress=self.progress_received.emit,
                                                   should_cancel=self._cancel.is_set)
        def completed(result):
            self.active_embedding = self.runtime.active_embedding_settings()
            self.embedding.reset(self.active_embedding, self.service.field_sources("embedding"))
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
            self.feedback.setText(result.configuration_warning or f"已切换嵌入模型，完成 {result.chunk_count} 个切片。")
        self._run("rebuild", rebuild, completed, "重建或新索引查询校验未完成，旧索引仍保持活动。请检查模型服务和存储权限，重新加载当前状态后重试。")

    @Slot(object)
    def show_progress(self, progress):
        self.progress.setRange(0, max(1, progress.total_chunks))
        self.progress.setValue(progress.completed_chunks)
        self.progress.setFormat(f"{progress.completed_chunks} / {progress.total_chunks} 个切片")
        if progress.phase == "verifying":
            self.feedback.setText(f"正在验证集合 {progress.collection_id} 的新索引可查询性；通过后才切换模型。")
        elif progress.source_id is not None:
            self.feedback.setText(f"正在重建集合 {progress.collection_id} / 资料 {progress.source_id}；导入和删除暂时暂停。")

    @staticmethod
    def _check_confirmed_target(draft, candidate):
        # External overrides may change while the confirmation dialog is open.
        fields = ("provider", "cloud_base_url", "cloud_model", "local_model", "ollama_model", "ollama_base_url")
        if any(getattr(draft, field) != getattr(candidate, field) for field in fields if hasattr(draft, field)):
            raise ValueError("配置来源已变化，请重新加载并确认目标服务。")

    def cancel_rebuild(self):
        self._cancel.set()
        self.cancel.setEnabled(False)
        self.feedback.setText("已请求取消，等待当前模型请求结束并清理暂存向量…")

    def clear_credential(self, form):
        if self.busy or not self.confirm("清除已保存密钥", "清除后该云端模型将无法使用，直到重新填写密钥。是否继续？"):
            return
        draft = form.draft()
        section = form.section
        def clear():
            self.service.clear_credential(section, draft)
            if section == "embedding":
                self.runtime.refresh_embedding_credential(draft.model_copy(update={"cloud_api_key": None}))
            else:
                current = self.runtime.settings.chat
                if chat_credential_name(current) == chat_credential_name(draft):
                    self.runtime.settings.chat = current.model_copy(update={"cloud_api_key": None})
        def cleared(_):
            form.key.clear()
            self.feedback.setText("已清除系统凭据库中的密钥。")
        self._run("clear", clear, cleared, "清除失败，请检查系统凭据库或外部配置来源。")

    def reload(self):
        def load():
            return self.service.load(), self.runtime.active_embedding_settings()
        def loaded(result):
            settings, self.active_embedding = result
            self.runtime.settings.chat = settings.chat
            self.runtime.refresh_embedding_credential(settings.embedding)
            self.chat.reset(settings.chat, self.service.field_sources("chat"))
            self.embedding.reset(settings.embedding, self.service.field_sources("embedding"))
            self.feedback.setText("已重新加载配置和当前生效状态。")
        self._run("reload", load, loaded, "加载失败，请检查配置文件格式及系统凭据库。")
