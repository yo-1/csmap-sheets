"""QGIS GUI integration. Copyright (C) 2026 Yoichi Wada. GPL-3.0-only."""

from pathlib import Path
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtCore import QEvent, QObject, QTimer
from qgis.PyQt.QtWidgets import (
    QApplication,
    QAbstractSpinBox,
    QComboBox,
)
try:
    from qgis.PyQt.QtGui import QAction  # Qt6
except ImportError:
    from qgis.PyQt.QtWidgets import QAction  # Qt5
from qgis.core import QgsApplication
from .provider import CSMapProvider


class _WheelGuard(QObject):
    """Prevent accidental value changes while the long dialog is scrolled."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and isinstance(
            obj, (QAbstractSpinBox, QComboBox)
        ):
            return True
        return super().eventFilter(obj, event)


class CSMapSheetsPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.provider = None
        self.action = None
        self.easy_action = None
        self.easy_task = None
        self.wheel_guard = _WheelGuard()

    def initProcessing(self):
        if self.provider is None:
            self.provider = CSMapProvider()
            QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):
        self.initProcessing()
        self.action = QAction(
            QIcon(str(Path(__file__).with_name("icon.svg"))),
            "CS立体図・国土基本図図郭出力",
            self.iface.mainWindow(),
        )
        self.action.triggered.connect(self.open_dialog)
        self.iface.addPluginToRasterMenu("CS Map Sheets", self.action)
        self.iface.addToolBarIcon(self.action)
        self.easy_action = QAction(
            QIcon(str(Path(__file__).with_name("icon.svg"))),
            "かんたん作成",
            self.iface.mainWindow(),
        )
        self.easy_action.triggered.connect(self.open_easy_wizard)
        self.iface.addPluginToRasterMenu("CS Map Sheets", self.easy_action)

    def open_easy_wizard(self):
        from qgis.PyQt.QtWidgets import QDialog, QMessageBox
        from qgis.core import (
            Qgis,
            QgsMessageLog,
            QgsProcessingAlgRunnerTask,
            QgsProcessingFeedback,
        )
        from processing.gui.Postprocessing import handleAlgorithmResults
        from processing.tools import dataobjects

        from .easy_params import build_parameters
        from .easy_wizard import EasyWizard

        wizard = EasyWizard(self.iface.mainWindow())
        if wizard.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            params = build_parameters(wizard.selection())
        except ValueError as exc:
            QMessageBox.warning(
                self.iface.mainWindow(), "かんたん作成", str(exc)
            )
            return
        alg = QgsApplication.processingRegistry().createAlgorithmById(
            "csmapsheets:create"
        )

        class WizardFeedback(QgsProcessingFeedback):
            def __init__(self):
                super().__init__()
                self.notices = []

            def pushWarning(self, warning):
                self.notices.append(warning)
                super().pushWarning(warning)

            def reportError(self, error, fatalError=False):
                self.notices.append(error)
                super().reportError(error, fatalError)

        feedback = WizardFeedback()
        context = dataobjects.createContext(feedback)
        task = QgsProcessingAlgRunnerTask(alg, params, context, feedback)

        def on_executed(success, result):
            if feedback.notices:
                QgsMessageLog.logMessage(
                    "\n".join(feedback.notices), "CS Map Sheets",
                    Qgis.MessageLevel.Warning,
                )
            if success:
                handleAlgorithmResults(alg, context, feedback, params)
            self._report_easy_outcome(success, result, feedback)

        task.executed.connect(on_executed)
        # タスク完了まで参照を保持する。
        self.easy_task = task
        QgsApplication.taskManager().addTask(task)

    def _report_easy_outcome(self, success, result, feedback):
        """Report the result without treating user cancellation as failure."""
        bar = self.iface.messageBar()
        if success:
            if feedback.notices:
                bar.pushWarning(
                    "CS Map Sheets",
                    "処理は完了しました。警告はメッセージログを確認してください。",
                )
            else:
                bar.pushSuccess(
                    "CS Map Sheets",
                    "かんたん作成が終わりました: "
                    + str(result.get("OUTPUT", "")),
                )
        elif feedback.isCanceled():
            bar.pushInfo(
                "CS Map Sheets",
                "かんたん作成を中止しました。部分成果は未完了です。",
            )
        else:
            bar.pushWarning(
                "CS Map Sheets",
                "かんたん作成に失敗しました。ログを確認してください。",
            )

    def open_dialog(self):
        import processing

        def protect_controls():
            dialog = QApplication.activeModalWidget()
            if dialog is None:
                return
            widgets = dialog.findChildren(
                QAbstractSpinBox
            ) + dialog.findChildren(QComboBox)
            for widget in widgets:
                widget.installEventFilter(self.wheel_guard)
                widget.setToolTip(
                    (widget.toolTip() + "\n" if widget.toolTip() else "")
                    + "誤操作防止のためマウスホイールでは変更できません。クリックまたはキー入力で設定してください。"
                )

        QTimer.singleShot(0, protect_controls)
        processing.execAlgorithmDialog("csmapsheets:create")

    def unload(self):
        if self.easy_action is not None:
            self.iface.removePluginRasterMenu(
                "CS Map Sheets", self.easy_action
            )
            self.easy_action.deleteLater()
            self.easy_action = None
        if self.action is not None:
            self.iface.removePluginRasterMenu("CS Map Sheets", self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action.deleteLater()
            self.action = None
        if self.provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None
