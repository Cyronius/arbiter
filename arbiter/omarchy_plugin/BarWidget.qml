import QtQuick
import Quickshell
import qs.Ui

// A pair of scales in the bar. A click brings up the Arbiter board.
BarWidget {
  id: root
  moduleName: "arbiter.board"

  // Focuses the board's window, or opens one. It sits beside this file.
  readonly property string opener: decodeURIComponent(String(Qt.resolvedUrl("open-board")).replace(/^file:\/\//, ""))

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "\uf24e"
    tooltipText: "Arbiter"
    onPressed: Quickshell.execDetached([root.opener])
  }
}
