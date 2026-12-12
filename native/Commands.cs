using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Web.Script.Serialization;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Geometry;
using Autodesk.AutoCAD.Runtime;
using AcApp = Autodesk.AutoCAD.ApplicationServices.Core.Application;

public class Commands {
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer {MaxJsonLength = int.MaxValue};
    static object Inspect(Database db) {
        var blocks = new List<object>();
        var layouts = new List<object>();
        using(var tr=db.TransactionManager.StartTransaction()) {
            var bt=(BlockTable)tr.GetObject(db.BlockTableId, OpenMode.ForRead);
            foreach(ObjectId id in bt) {
                var rec = (BlockTableRecord)tr.GetObject(id,OpenMode.ForRead);
                if (rec.IsLayout) {
                    var lo = (Layout)tr.GetObject(rec.LayoutId,OpenMode.ForRead);
                    var refs = new List<object>(); var tables = new List<object>();
                    foreach(ObjectId eid in rec) {
                        var e=tr.GetObject(eid,OpenMode.ForRead);
                        if(e is Table tab) {
                            if((long)tab.Rows.Count*tab.Columns.Count > 200000) throw new InvalidDataException("Oversized table");
                            var rows=new List<string[]>();
                            for(int r=0;r<tab.Rows.Count;r++)
                                rows.Add(Enumerable.Range(0,tab.Columns.Count).Select(i=>tab.Cells[r,i].TextString).ToArray());
                            tables.Add(new {handle=e.Handle.ToString(),rows});
                        } else if(e is BlockReference br) {
                            var main=(BlockTableRecord)tr.GetObject(br.IsDynamicBlock?br.DynamicBlockTableRecord:br.BlockTableRecord,OpenMode.ForRead);
                            var atts=new Dictionary<string,string>();
                            foreach(ObjectId aid in br.AttributeCollection) {
                                if(tr.GetObject(aid,OpenMode.ForRead) is AttributeReference att)
                                    atts[att.Tag]=att.TextString;
                            }
                            refs.Add(new {name=main.Name,handle=e.Handle.ToString(),layer=br.Layer,attributes=atts,
                                position=new[]{br.Position.X,br.Position.Y,br.Position.Z},scale=br.ScaleFactors.X, angle=br.Rotation});
                        }
                    }
                    layouts.Add(new {name=lo.LayoutName, tab=lo.TabOrder, model=lo.ModelType, references=refs,tables});
                    continue;
                }
                if(rec.IsAnonymous || rec.IsDependent || rec.IsFromExternalReference || rec.Name.StartsWith("*")) continue;
                var tags=new List<string>();var kinds=new HashSet<string>();
                int count=0;
                foreach(ObjectId eid in rec) {
                    var ent=tr.GetObject(eid,OpenMode.ForRead);
                    if (ent is AttributeDefinition ad) tags.Add(ad.Tag);
                    count++;kinds.Add(ent.GetType().Name);
                }
                blocks.Add(new {name=rec.Name,handle=rec.Handle.ToString(),count,dynamic=rec.IsDynamicBlock,
                    attributes=tags,units=rec.Units.ToString(),types=kinds.OrderBy(s=>s).ToArray(),
                    origin=new[]{rec.Origin.X,rec.Origin.Y,rec.Origin.Z}});
            }
            tr.Commit();
        }
        return new {units=db.Insunits.ToString(),blocks,layouts};
    }
    static void Copy(Database db,string[] names,string dest) {
        using (var output=new Database(true,true)) {
            var ids=new ObjectIdCollection();
            using(var t=db.TransactionManager.StartTransaction()) {
                var bt=(BlockTable)t.GetObject(db.BlockTableId,OpenMode.ForRead);
                foreach(var name in names) {
                    var b=(BlockTableRecord)t.GetObject(bt[name],OpenMode.ForRead);
                    if(b.IsAnonymous || b.IsLayout || b.IsDependent || b.IsFromExternalReference) throw new InvalidDataException(name);
                    ids.Add(b.ObjectId);
                }
                t.Commit();
            }
            output.Insunits=db.Insunits;
            db.WblockCloneObjects(ids,output.BlockTableId,new IdMapping(),DuplicateRecordCloning.Ignore,false);
            using(var t=output.TransactionManager.StartTransaction()) {
                var bt=(BlockTable)t.GetObject(output.BlockTableId,OpenMode.ForRead);
                var ms=(BlockTableRecord)t.GetObject(bt[BlockTableRecord.ModelSpace],OpenMode.ForWrite);
                double cur=0;
                foreach(var name in names) {
                    var def=(BlockTableRecord)t.GetObject(bt[name],OpenMode.ForRead);
                    var br=new BlockReference(Point3d.Origin,bt[name]);
                    ms.AppendEntity(br);t.AddNewlyCreatedDBObject(br,true);
                    foreach(ObjectId eid in def) {
                        if(!(t.GetObject(eid,OpenMode.ForRead) is AttributeDefinition tag) || tag.Constant) continue;
                        var attr=new AttributeReference();
                        attr.SetAttributeFromBlock(tag,br.BlockTransform);
                        br.AttributeCollection.AppendAttribute(attr);t.AddNewlyCreatedDBObject(attr,true);
                    }
                    try {
                        var ex=br.GeometricExtents;
                        br.TransformBy(Matrix3d.Displacement(new Point3d(cur,0,0)-ex.MinPoint));
                        cur+=Math.Max(50,(ex.MaxPoint.X-ex.MinPoint.X)*1.25);
                    } catch(Autodesk.AutoCAD.Runtime.Exception) {cur+=1000;}
                }
                t.Commit();
            }
            output.SaveAs(dest,DwgVersion.Current);
        }
    }
    public class Placement {
        public string name {get;set;}
        public double[] point {get;set;}
        public double rotation_deg {get;set;}
        public double scale {get;set;}
        public string layer {get;set;}
        public Dictionary<string,string> attributes {get;set;}
    }

    static void Place(Database db,Placement[] rows,string dir) {
        string target=Path.Combine(dir,"target.dwg");
        bool blank=!File.Exists(target);
        using(var output=new Database(blank,true)) {
            if(blank) output.Insunits=UnitsValue.Millimeters;
            else {
                output.ReadDwgFile(target,FileOpenMode.OpenForReadAndAllShare,true,"");
                output.CloseInput(true);
            }
            if(output.Insunits!=UnitsValue.Millimeters) throw new InvalidDataException("Target in mm required");
            var ids=new ObjectIdCollection();
            using(var t=db.TransactionManager.StartTransaction())
            using(var check=output.TransactionManager.StartTransaction()) {
                var bt=(BlockTable)t.GetObject(db.BlockTableId,OpenMode.ForRead);
                var existing=(BlockTable)check.GetObject(output.BlockTableId,OpenMode.ForRead);
                foreach(var name in rows.Select(r=>r.name).Distinct()) {
                    if(existing.Has(name))throw new InvalidDataException("Name conflict: "+name);
                    ids.Add(bt[name]);
                }
                check.Commit();
                t.Commit();
            }
            db.WblockCloneObjects(ids,output.BlockTableId,new IdMapping(),DuplicateRecordCloning.Ignore,false);
            var prior=HostApplicationServices.WorkingDatabase;
            try {
                HostApplicationServices.WorkingDatabase=output;
                using(var t=output.TransactionManager.StartTransaction()) {
                    var bt=(BlockTable)t.GetObject(output.BlockTableId,OpenMode.ForRead);
                    var ms=(BlockTableRecord)t.GetObject(bt[BlockTableRecord.ModelSpace],OpenMode.ForWrite);
                    var layers=(LayerTable)t.GetObject(output.LayerTableId,OpenMode.ForRead);
                    foreach(var row in rows) {
                        if(!layers.Has(row.layer)) {
                            if(!layers.IsWriteEnabled)layers.UpgradeOpen();
                            var rec=new LayerTableRecord {Name=row.layer};
                            layers.Add(rec);t.AddNewlyCreatedDBObject(rec,true);
                        }
                        var point=new Point3d(row.point[0],row.point[1],row.point[2]);
                        var br=new BlockReference(point,bt[row.name]);
                        br.SetDatabaseDefaults(output);
                        br.ScaleFactors=new Scale3d(row.scale);
                        br.Rotation=row.rotation_deg*Math.PI/180;
                        br.Layer=row.layer;
                        ms.AppendEntity(br);t.AddNewlyCreatedDBObject(br,true);
                        var def=(BlockTableRecord)t.GetObject(bt[row.name],OpenMode.ForRead);
                        foreach(ObjectId eid in def) {
                            if(!(t.GetObject(eid,OpenMode.ForRead) is AttributeDefinition tag)||tag.Constant)continue;
                            var attr=new AttributeReference();
                            attr.SetAttributeFromBlock(tag,br.BlockTransform);
                            if(row.attributes.TryGetValue(tag.Tag,out var value)) attr.TextString=value;
                            br.AttributeCollection.AppendAttribute(attr);t.AddNewlyCreatedDBObject(attr,true);
                            attr.AdjustAlignment(output);
                        }
                    }
                    t.Commit();
                }
                output.SaveAs(Path.Combine(dir,"library.dwg"),DwgVersion.Current);
            } finally {HostApplicationServices.WorkingDatabase=prior;}
        }
    }

    [CommandMethod("AECDESIGNKIT")]
    public static void Run() {
        string dir=Environment.GetEnvironmentVariable("AEC_KIT_STAGE");
        string result=Path.Combine(dir,"result.json");
        try {
            var names=Json.Deserialize<string[]>(File.ReadAllText(Path.Combine(dir,"names.json")));
            var db=AcApp.DocumentManager.MdiActiveDocument.Database;
            string placements=Path.Combine(dir,"placements.json");
            if(File.Exists(placements)) Place(db,Json.Deserialize<Placement[]>(File.ReadAllText(placements)),dir);
            else if(names.Length>0)Copy(db,names,Path.Combine(dir,"library.dwg"));
            File.WriteAllText(result,Json.Serialize(Inspect(db)));
        } catch(System.Exception ex) {
            File.WriteAllText(result,Json.Serialize(new {error=ex.ToString()}));
        }
    }
}
