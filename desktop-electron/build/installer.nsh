!macro customInstall
  ; Оркестратор ставится текущему пользователю в его профиль.
  ; lan-route.ps1 при установке не запускается: он просит права администратора.
!macroend

!macro customUnInstallCheck
  ${if} $R0 != 0
    DetailPrint "Old version uninstaller exit code $R0: installing over it"
  ${endif}
  ClearErrors
!macroend
!macro customUnInstallCheckCurrentUser
  !insertmacro customUnInstallCheck
!macroend
