// SPDX-License-Identifier: LGPL-2.1-or-later

/***************************************************************************
 *   Copyright (c) 2023 Wandererfan <wandererfan@gmail.com>                *
 *                                                                         *
 *   This file is part of FreeCAD.                                         *
 *                                                                         *
 *   FreeCAD is free software: you can redistribute it and/or modify it    *
 *   under the terms of the GNU Lesser General Public License as           *
 *   published by the Free Software Foundation, either version 2.1 of the  *
 *   License, or (at your option) any later version.                       *
 *                                                                         *
 *   FreeCAD is distributed in the hope that it will be useful, but        *
 *   WITHOUT ANY WARRANTY; without even the implied warranty of            *
 *   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU      *
 *   Lesser General Public License for more details.                       *
 *                                                                         *
 *   You should have received a copy of the GNU Lesser General Public      *
 *   License along with FreeCAD. If not, see                               *
 *   <https://www.gnu.org/licenses/>.                                      *
 *                                                                         *
 **************************************************************************/

#pragma once

#include <Mod/Part/PartGlobal.h>

#include "MeasureInfo.h"
#include <optional>


namespace Part
{


//! Optional bridge for geometry that cannot be exposed as a Part shape.
//! Only individual, conventional subshapes may be returned. The result is
//! a private copy in the provided frame. A null shape declines the query.
class PartExport MeasureShapeProvider
{
public:
    virtual ~MeasureShapeProvider() = default;
    //! A missing producer result defers consumers. A missing element in a
    //! published result is a real measurement error.
    virtual bool hasMeasureGeometry() const = 0;
    virtual TopoDS_Shape copyForMeasure(const char* element, const Base::Matrix4D& frame) const = 0;
};

class PartExport MeasureClient
{
public:
    static void initialize();

    //! An empty optional means ordinary Part dispatch should continue.
    //! A present but null shape must never fall back to a parent shape.
    static std::optional<TopoDS_Shape> providedShape(
        const App::DocumentObject* root,
        const char* subName
    );

    static CallbackRegistrationList reportLengthCB();
    static CallbackRegistrationList reportPositionCB();
    static CallbackRegistrationList reportAreaCB();
    static CallbackRegistrationList reportAngleCB();
    static CallbackRegistrationList reportDistanceCB();
    static CallbackRegistrationList reportRadiusCB();
};


}  // namespace Part
