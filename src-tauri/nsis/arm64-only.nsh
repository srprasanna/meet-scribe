; The ARM64 installer refuses other computers (design D11): it uses the same folder as the x64
; one, so it would replace a working app with one that cannot start. Tauri does not check this.
; Only src-tauri/tauri.arm64.conf.json includes this file.

; When the window opens, before any page: the reinstall page can remove the installed app.
!define MUI_CUSTOMFUNCTION_GUIINIT Arm64OnlyGuiInit
Function Arm64OnlyGuiInit
  ${IfNot} ${IsNativeARM64}
    ; Updates pass /P and must not wait for an answer. The template's own variable for it is
    ; declared after this file is included, so read the command line again.
    ClearErrors
    ${GetOptions} $CMDLINE "/P" $R9
    ${If} ${Errors}
      MessageBox MB_OK|MB_ICONSTOP "This installer is for ARM64 computers. Download the x64 installer instead."
    ${EndIf}
    SetErrorLevel 3
    Quit
  ${EndIf}
FunctionEnd

; Silent installs open no window. Sections run in the order they are declared, so this one runs
; before the template installs WebView2 and creates the app's folder.
Section "-Arm64Only"
  ${IfNot} ${IsNativeARM64}
    SetErrorLevel 3
    Quit
  ${EndIf}
SectionEnd
