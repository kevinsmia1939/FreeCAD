# SPDX-License-Identifier: LGPL-2.1-or-later

add_subdirectory(App)

if(BUILD_GUI)
    add_subdirectory(Gui)
endif()

if(ENABLE_DEVELOPER_TESTS)
    add_subdirectory(Tests)
endif()

set(Implicit_Python
    Init.py
    ImplicitBuildFeedback.py
    ImplicitCommands.py
    ImplicitConsumers.py
    ImplicitMaterial.py
    ImplicitCylinder.py
    ImplicitGyroidCreate.py
    ImplicitMixed.py
    ImplicitMixedCreate.py
    ImplicitMixedRecompute.py
    ImplicitNative.py
    ImplicitOCCT.py
    ImplicitOperands.py
    ImplicitPartBoolean.py
    ImplicitPatch.py
    ImplicitSection.py
    ImplicitReference.py
    ImplicitSelection.py
    ImplicitSolid.py
    ImplicitSolidBatch.py
    ImplicitSolidCreate.py
    ImplicitSolidRecompute.py
    ImplicitSourceEdit.py
    ImplicitSurfaceJobs.py
    ImplicitTaskBatch.py
    ImplicitTrim.py
    ImplicitTrimEdit.py
    ImplicitTrimGui.py
    ImplicitWorkbench.py
)
set(Implicit_Scripts ${Implicit_Python} Resources/icons/ImplicitGyroid.svg)

add_custom_target(ImplicitScripts ALL SOURCES ${Implicit_Scripts})

fc_target_copy_resource(ImplicitScripts
    ${CMAKE_CURRENT_SOURCE_DIR}
    ${CMAKE_BINARY_DIR}/Mod/Implicit
    ${Implicit_Scripts})

install(FILES ${Implicit_Python} DESTINATION Mod/Implicit)
install(FILES Resources/icons/ImplicitGyroid.svg DESTINATION Mod/Implicit/Resources/icons)
