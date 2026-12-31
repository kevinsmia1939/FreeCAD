# SPDX-License-Identifier: LGPL-2.1-or-later

set(Implicit_LIBS FreeCADApp)

set(Implicit_SRCS
    AppImplicit.cpp
    PropertyBuildFeedback.cpp
    PropertyBuildFeedback.h
    Feature.cpp
    Feature.h
    Field.cpp
    Field.h
    FieldGraph.cpp
    FieldGraph.h
    Shape.cpp
    Shape.h
    SurfaceMesh.cpp
    SurfaceMesh.h
)

add_library(Implicit SHARED ${Implicit_SRCS})

# Never build/load native OCCT 8 face code against the OCCT 7 compatibility ABI.
if(FREECAD_OCCT_BUILD_DIR AND OCC_VERSION_STRING VERSION_GREATER_EQUAL 8.0.0)
    target_sources(Implicit PRIVATE NativeGeometry.h NativeGeometry.cpp CylinderGeometry.h CylinderGeometry.cpp
        CylinderBoundary.h TrimGeometry.h TrimGeometry.cpp TrimNaming.cpp
        TrimIntersection.cpp TrimCapsule.h)
    if(BUILD_PART AND IMPLICIT_OCCT_SOURCE_DIR)
        target_sources(Implicit PRIVATE NativeReference.h NativeReference.cpp)
    endif()
    target_compile_definitions(Implicit PRIVATE IMPLICIT_WITH_NATIVE_GEOMETRY)
    target_include_directories(Implicit SYSTEM PRIVATE ${OCC_INCLUDE_DIR})
    find_package(Threads REQUIRED)
    add_library(ImplicitNativeWork SHARED NativeSolidJob.cpp NativeSolidJob.h
        CheckedDisplay.cpp CheckedDisplay.h CylinderPreview.cpp CylinderPreview.h
        NativeTrim.cpp NativeTrim.h TrimCarrier.cpp TrimContacts.h TrimDisplay.cpp TrimDisplay.h
        PreviewContacts.h NativeWorkExport.h)
    target_include_directories(ImplicitNativeWork PUBLIC
        ${CMAKE_BINARY_DIR} ${CMAKE_BINARY_DIR}/src ${CMAKE_SOURCE_DIR}/src)
    target_include_directories(ImplicitNativeWork SYSTEM PUBLIC ${OCC_INCLUDE_DIR})
    target_link_libraries(ImplicitNativeWork PUBLIC FreeCADApp TKTopAlgo TKMesh Threads::Threads PRIVATE TKBO)
    target_compile_warn_error(ImplicitNativeWork)
    set_bin_dir(ImplicitNativeWork)
    install(TARGETS ImplicitNativeWork DESTINATION ${CMAKE_INSTALL_LIBDIR})
    target_link_libraries(Implicit ImplicitNativeWork)
    # Explicit native execution test; does not enter the normal application build.
    add_executable(ImplicitCylinderWorkTests EXCLUDE_FROM_ALL ../Tests/CylinderWork.cpp)
    target_include_directories(ImplicitCylinderWorkTests PRIVATE
        ${CMAKE_BINARY_DIR} ${CMAKE_BINARY_DIR}/src ${CMAKE_SOURCE_DIR}/src)
    target_include_directories(ImplicitCylinderWorkTests SYSTEM PRIVATE ${OCC_INCLUDE_DIR})
    target_link_libraries(ImplicitCylinderWorkTests Implicit)
    set_target_properties(ImplicitCylinderWorkTests PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
    if(NOT EXISTS "${OCC_INCLUDE_DIR}/BRep_ImplicitTool.hxx"
       OR NOT EXISTS "${OCC_INCLUDE_DIR}/BRepClass3d_ImplicitTrim.hxx"
       OR NOT EXISTS "${OCC_INCLUDE_DIR}/BRepClass3d_ImplicitBody.hxx"
       OR NOT EXISTS "${OCC_INCLUDE_DIR}/BRepClass3d_ImplicitTrimIO.hxx"
       OR NOT EXISTS "${OCC_INCLUDE_DIR}/BRepClass3d_ImplicitContactTree.hxx")
        message(FATAL_ERROR "Selected OCCT build lacks native implicit face or solid support")
    endif()
    add_library(_ImplicitOCCT SHARED AppNativeOCCT.cpp NativeBindings.h
        TrimBindings.cpp TrimCapsule.h)
    target_include_directories(_ImplicitOCCT SYSTEM PRIVATE ${OCC_INCLUDE_DIR})
    target_link_libraries(_ImplicitOCCT PRIVATE ImplicitNativeWork Python3::Python)
    if(BUILD_PART)
        target_link_libraries(_ImplicitOCCT PRIVATE Part)
        target_compile_definitions(_ImplicitOCCT PRIVATE IMPLICIT_WITH_PART_BRIDGE)
        target_include_directories(_ImplicitOCCT PRIVATE
            ${CMAKE_BINARY_DIR} ${CMAKE_BINARY_DIR}/src ${CMAKE_SOURCE_DIR}/src)
    endif()
    target_compile_warn_error(_ImplicitOCCT)
    set_bin_dir(_ImplicitOCCT)
    set_python_prefix_suffix(_ImplicitOCCT)
    add_dependencies(Implicit _ImplicitOCCT)
    install(TARGETS _ImplicitOCCT DESTINATION ${CMAKE_INSTALL_LIBDIR})
endif()

# Use the fork's kernel implementation in a native source build. Compatibility
# builds compile only the new extension against installed OCCT, without mixing
# the fork's general headers into an older OCCT ABI.
set(IMPLICIT_OCCT_SOURCE_DIR "" CACHE PATH "OCCT fork source with signed-distance extension")
if(IMPLICIT_OCCT_SOURCE_DIR)
    set(_implicit_occt_dir "${IMPLICIT_OCCT_SOURCE_DIR}/src/ModelingAlgorithms/TKTopAlgo/BRepClass3d")
    if(NOT EXISTS "${_implicit_occt_dir}/BRepClass3d_SignedDistance.cxx")
        message(FATAL_ERROR "OCCT fork signed-distance source missing")
    endif()
    target_sources(Implicit PRIVATE BRepField.cpp BRepField.h)
    if(FREECAD_OCCT_BUILD_DIR)
        if(NOT EXISTS "${OCC_INCLUDE_DIR}/BRepClass3d_SignedDistance.hxx")
            message(FATAL_ERROR "Selected OCCT build lacks the fork's signed-distance extension")
        endif()
    else()
        target_sources(Implicit PRIVATE "${_implicit_occt_dir}/BRepClass3d_SignedDistance.cxx")
        configure_file("${_implicit_occt_dir}/BRepClass3d_SignedDistance.hxx"
            "${CMAKE_CURRENT_BINARY_DIR}/occt-implicit-include/BRepClass3d_SignedDistance.hxx" COPYONLY)
        target_include_directories(Implicit PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/occt-implicit-include")
    endif()
    target_include_directories(Implicit SYSTEM PRIVATE ${OCC_INCLUDE_DIR})
    target_link_directories(Implicit PRIVATE ${OCC_LIBRARY_DIR})
    target_link_libraries(Implicit ${OCC_LIBRARIES})
    target_compile_definitions(Implicit PRIVATE IMPLICIT_WITH_OCCT_BRIDGE)
    if(BUILD_PART)
        target_link_libraries(Implicit Part)
        target_compile_definitions(Implicit PRIVATE IMPLICIT_WITH_PART_BRIDGE)
    endif()
endif()

target_include_directories(Implicit PRIVATE
    ${CMAKE_BINARY_DIR}
    ${CMAKE_BINARY_DIR}/src
    ${CMAKE_SOURCE_DIR}/src
    ${CMAKE_CURRENT_BINARY_DIR}
)

target_include_directories(Implicit SYSTEM PRIVATE ${nlohmann_json_INCLUDE_DIRS})

target_link_libraries(Implicit ${Implicit_LIBS})
target_compile_warn_error(Implicit)

set_bin_dir(Implicit)
set_python_prefix_suffix(Implicit)

install(TARGETS Implicit DESTINATION ${CMAKE_INSTALL_LIBDIR})
