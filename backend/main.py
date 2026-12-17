from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Header, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
from jose import JWTError, jwt
from passlib.context import CryptContext
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
import pandas as pd
from typing import Optional, List, Dict


from models import (
    SessionLocal, User, Dataset, Experiment, RegisteredModel, Deployment,
    UserCreate, DatasetCreate, ExperimentCreate, ModelRegister, DeploymentCreate, PredictionRequest
)
from ml_utils import (
    init_minio, upload_dataset, train_model, load_mlflow_model,
    delete_dataset_file, delete_mlflow_run
)
from routing import routing_config

import uuid
import os
import secrets

import serving_activation as serving

# Constants
SECRET_KEY = "supersecretkey"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
BACKEND_SESSION_ID = str(uuid.uuid4())

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/v1/auth/login")

app = FastAPI(title="MLOps MVP API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.on_event("startup")
def startup_event():
    init_minio()
    serving.initialize()
    db = SessionLocal()
    try:
        # Backfill target_column for existing experiments from MLflow schema
        exps = db.query(Experiment).filter(Experiment.target_column.is_(None), Experiment.run_id.isnot(None)).all()
        if exps:
            import mlflow
            for e in exps:
                try:
                    schema_dict = mlflow.artifacts.load_dict(f"runs:/{e.run_id}/explicit_schema.json")
                    if schema_dict and "target_column" in schema_dict:
                        e.target_column = schema_dict["target_column"]
                except Exception:
                    pass
            db.commit()

    finally:
        db.close()

# Auth Utils
def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

def get_password_hash(password):
    return pwd_context.hash(password)

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise HTTPException(status_code=401)
    except JWTError:
        raise HTTPException(status_code=401)
    user = db.query(User).filter(User.username == username).first()
    if user is None:
        raise HTTPException(status_code=401)
    return user

# Auth Routes
@app.post("/api/v1/auth/register")
def register(user: UserCreate, db: Session = Depends(get_db)):
    db_user = db.query(User).filter(User.username == user.username).first()
    if db_user:
        raise HTTPException(status_code=400, detail="Username already registered")
    hashed_password = get_password_hash(user.password)
    new_user = User(username=user.username, hashed_password=hashed_password)
    db.add(new_user)
    db.commit()
    return {"message": "User registered successfully"}

@app.post("/api/v1/auth/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == form_data.username).first()
    if not user:
        raise HTTPException(status_code=400, detail="Account does not exist")
    if not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect password")
    access_token = create_access_token(data={"sub": user.username})
    return {
        "access_token": access_token, 
        "token_type": "bearer",
        "backend_session_id": BACKEND_SESSION_ID
    }

@app.post("/api/v1/auth/refresh")
def refresh_token(current_user: User = Depends(get_current_user)):
    new_token = create_access_token(data={"sub": current_user.username})
    return {
        "access_token": new_token,
        "token_type": "bearer",
        "backend_session_id": BACKEND_SESSION_ID
    }

@app.get("/health")
@app.get("/api/v1/health")
def health_check(db: Session = Depends(get_db)):
    pool = serving.state(db)
    active = 0
    if pool and pool.phase in serving.AVAILABLE:
        active = (db.query(Deployment).join(RegisteredModel, Deployment.model_id == RegisteredModel.id)
                  .join(Experiment, RegisteredModel.experiment_id == Experiment.id)
                  .filter(Experiment.run_id == pool.active_run).count())
    return {
        "status": "healthy",
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "session_id": BACKEND_SESSION_ID,
        "active_deployments": active
    }

@app.get("/api/v1/auth/session")
def get_session_info():
    return {"session_id": BACKEND_SESSION_ID}

# Resource Cleanup Helpers
def check_resource_ownership(resource, current_user: User):
    if hasattr(resource, 'user_id') and resource.user_id is not None:
        if resource.user_id != current_user.id:
            raise HTTPException(status_code=403, detail="Not authorized to delete this resource")

def delete_deployment_internal(dep: Deployment, db: Session):
    db.delete(dep)

def delete_model_internal(model: RegisteredModel, db: Session):
    deployments = db.query(Deployment).filter(Deployment.model_id == model.id).all()
    for dep in deployments:
        delete_deployment_internal(dep, db)
    db.delete(model)

def check_serving_runs_before_deletion(experiments, db: Session):
    if not experiments:
        return
    if not serving.try_transaction_lock(db, shared=True):
        raise HTTPException(status_code=409, detail="Model transition is in progress")
    pool = serving.state(db)
    if pool and any(exp.run_id and exp.run_id in (pool.active_run, pool.target_run) for exp in experiments):
        raise HTTPException(status_code=409, detail="Cannot delete the active or pending serving run")

def delete_experiment_internal(exp: Experiment, db: Session):
    models = db.query(RegisteredModel).filter(RegisteredModel.experiment_id == exp.id).all()
    for m in models:
        delete_model_internal(m, db)
    if exp.run_id:
        delete_mlflow_run(exp.run_id)
    db.delete(exp)

def delete_dataset_internal(ds: Dataset, db: Session):
    exps = db.query(Experiment).filter(Experiment.dataset_id == ds.id).all()
    for e in exps:
        delete_experiment_internal(e, db)
    if ds.file_path:
        delete_dataset_file(ds.file_path)
    db.delete(ds)

# Dataset Routes
@app.post("/api/v1/datasets")
def create_dataset(
    name: str = Form(...),
    description: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    if not file.filename.endswith(".csv"):
        raise HTTPException(status_code=400, detail="Only CSV files are supported")
        
    try:
        filename = f"{datetime.utcnow().timestamp()}_{file.filename}"
        s3_path = upload_dataset(file.file, filename)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Storage error: {str(e)}")
        
    dataset = Dataset(name=name, description=description, file_path=filename, user_id=current_user.id)
    db.add(dataset)
    db.commit()
    db.refresh(dataset)
    return {"success": True, "dataset": dataset}

@app.get("/api/v1/datasets")
def get_datasets(
    skip: int = 0,
    limit: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    query = db.query(Dataset)
    if limit is not None and limit > 0:
        return query.offset(skip).limit(limit).all()
    return query.all()

@app.delete("/api/v1/datasets/{dataset_id}")
def delete_dataset(dataset_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    ds = db.query(Dataset).filter(Dataset.id == dataset_id).first()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found")
    check_resource_ownership(ds, current_user)
    check_serving_runs_before_deletion(db.query(Experiment).filter_by(dataset_id=ds.id).all(), db)
    delete_dataset_internal(ds, db)
    db.commit()
    return {"success": True, "message": f"Dataset {dataset_id} deleted successfully"}

@app.delete("/api/v1/datasets")
def clear_datasets(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    datasets = db.query(Dataset).filter((Dataset.user_id == current_user.id) | (Dataset.user_id.is_(None))).all()
    count = len(datasets)
    if datasets:
        check_serving_runs_before_deletion(
            db.query(Experiment).filter(Experiment.dataset_id.in_([ds.id for ds in datasets])).all(), db
        )
    for ds in datasets:
        delete_dataset_internal(ds, db)
    db.commit()
    return {"success": True, "message": f"Successfully cleared {count} datasets", "count": count}

# Training Routes
@app.post("/api/v1/training/jobs")
def start_training(req: ExperimentCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    dataset = db.query(Dataset).filter(Dataset.id == req.dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found")
        
    exp = Experiment(
        name=f"{dataset.name}_{req.algorithm}",
        dataset_id=dataset.id,
        algorithm=req.algorithm,
        target_column=req.target_column,
        status="running",
        created_at=datetime.utcnow(),
        user_id=current_user.id
    )
    db.add(exp)
    db.commit()
    db.refresh(exp)

    try:
        result = train_model(dataset.file_path, req.target_column, req.algorithm)
        exp.algorithm = result["resolved_algorithm"]
        exp.target_column = req.target_column
        exp.task_type = result["task_type"]
        exp.primary_metric = result["primary_metric"]
        exp.accuracy = result["primary_metric_value"]
        exp.metrics = result["metrics"]
        exp.run_id = result["run_id"]
        exp.status = "completed"
        db.commit()
        db.refresh(exp)
        return {"success": True, "experiment": exp.to_dict()}
    except Exception as e:
        safe_error = str(e)
        db.rollback()
        try:
            exp.status = "failed"
            exp.error_message = safe_error
            db.commit()
        except Exception:
            db.rollback()
        raise HTTPException(status_code=400, detail=f"Training failed: {safe_error}")

@app.get("/api/v1/experiments")
def get_experiments(
    skip: int = 0,
    limit: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    query = db.query(Experiment).order_by(Experiment.id.desc())
    if limit is not None and limit > 0:
        experiments = query.offset(skip).limit(limit).all()
    else:
        experiments = query.all()
    updated = False
    for exp in experiments:
        if not exp.target_column and exp.run_id:
            try:
                import mlflow
                schema_dict = mlflow.artifacts.load_dict(f"runs:/{exp.run_id}/explicit_schema.json")
                if schema_dict and "target_column" in schema_dict:
                    exp.target_column = schema_dict["target_column"]
                    updated = True
            except Exception:
                pass
    if updated:
        try:
            db.commit()
        except Exception:
            db.rollback()
    return [exp.to_dict() for exp in experiments]

@app.delete("/api/v1/experiments/{experiment_id}")
def delete_experiment(experiment_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    exp = db.query(Experiment).filter(Experiment.id == experiment_id).first()
    if not exp:
        raise HTTPException(status_code=404, detail="Experiment not found")
    check_resource_ownership(exp, current_user)
    check_serving_runs_before_deletion([exp], db)
    delete_experiment_internal(exp, db)
    db.commit()
    return {"success": True, "message": f"Experiment {experiment_id} deleted successfully"}

@app.delete("/api/v1/experiments")
def clear_experiments(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    experiments = db.query(Experiment).filter((Experiment.user_id == current_user.id) | (Experiment.user_id.is_(None))).all()
    count = len(experiments)
    check_serving_runs_before_deletion(experiments, db)
    for exp in experiments:
        delete_experiment_internal(exp, db)
    db.commit()
    return {"success": True, "message": f"Successfully cleared {count} experiments", "count": count}

# Model Registry
@app.post("/api/v1/models")
def register_model(req: ModelRegister, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    exp = db.query(Experiment).filter(Experiment.id == req.experiment_id).first()
    if exp is None:
        raise HTTPException(status_code=404, detail="Experiment not found")
    model = RegisteredModel(name=req.name, experiment_id=req.experiment_id, version="v1", user_id=current_user.id)
    db.add(model)
    db.commit()
    db.refresh(model)
    return {"success": True, "model": model}

@app.get("/api/v1/models")
def get_models(
    skip: int = 0,
    limit: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    query = db.query(RegisteredModel)
    if limit is not None and limit > 0:
        return query.offset(skip).limit(limit).all()
    return query.all()

@app.delete("/api/v1/models/{model_id}")
def delete_model(model_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    model = db.query(RegisteredModel).filter(RegisteredModel.id == model_id).first()
    if not model:
        raise HTTPException(status_code=404, detail="Model not found")
    check_resource_ownership(model, current_user)
    delete_model_internal(model, db)
    db.commit()
    return {"success": True, "message": f"Model {model_id} deleted successfully"}

@app.delete("/api/v1/models")
def clear_models(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    models = db.query(RegisteredModel).filter((RegisteredModel.user_id == current_user.id) | (RegisteredModel.user_id.is_(None))).all()
    count = len(models)
    for m in models:
        delete_model_internal(m, db)
    db.commit()
    return {"success": True, "message": f"Successfully cleared {count} registered models", "count": count}

# Deployment
@app.post("/api/v1/models/{model_id}/deploy")
def deploy_model(model_id: int, req: DeploymentCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    existing = db.query(Deployment).filter(Deployment.name == req.name).first()
    if existing:
        raise HTTPException(status_code=400, detail="Deployment name already exists")
        
    model_record = db.query(RegisteredModel).filter(RegisteredModel.id == model_id).first()
    if not model_record:
        raise HTTPException(status_code=404, detail="Model not found")
    
    exp = db.query(Experiment).filter(Experiment.id == model_record.experiment_id).first()
    
    # Load model into memory dynamically
    try:
        load_mlflow_model(exp.run_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
        
    deployment = Deployment(
        name=req.name,
        model_id=model_id,
        endpoint=f"/api/v1/predict/{req.name}",
        status="active",
        user_id=current_user.id
    )
    db.add(deployment)
    db.commit()
    db.refresh(deployment)
    
    pool = serving.state(db)
    deployed = {column.name: getattr(deployment, column.name) for column in Deployment.__table__.columns}
    deployed.update(run_id=exp.run_id,
                    status="active" if pool and pool.phase in serving.AVAILABLE
                    and exp.run_id == pool.active_run else "pending")
    return {"success": True, "deployment": deployed}

@app.get("/api/v1/deployments")
def get_deployments(
    skip: int = 0,
    limit: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    pool = serving.state(db)
    query = (db.query(Deployment, Experiment.run_id, RegisteredModel.user_id, Experiment.user_id)
             .join(RegisteredModel, Deployment.model_id == RegisteredModel.id)
             .join(Experiment, RegisteredModel.experiment_id == Experiment.id))
    if limit is not None and limit > 0:
        query = query.offset(skip).limit(limit)
    return [{**{column.name: getattr(dep, column.name) for column in Deployment.__table__.columns},
             "run_id": run_id, "can_activate": dep.user_id == current_user.id
             and model_owner in (None, current_user.id) and experiment_owner in (None, current_user.id),
             "status": "active" if pool and pool.phase in serving.AVAILABLE
             and run_id == pool.active_run else "pending"}
            for dep, run_id, model_owner, experiment_owner in query.all()]

@app.get("/api/v1/serving-pool")
def serving_pool(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    pool = serving.state(db)
    if pool is None:
        raise HTTPException(status_code=503, detail="Serving state is not initialized")
    count = pool.ready_replicas
    if pool.phase in serving.AVAILABLE and (serving.SA / "token").exists():
        try:
            count = serving.PoolCluster().ready_count(pool.active_run)
        except (OSError, ValueError, KeyError):
            count = 0
    return {"active_run": pool.active_run, "target_run": pool.target_run, "phase": pool.phase,
            "ready_replicas": count, "expected_replicas": 3, "message": pool.message,
            "activation_enabled": bool(os.getenv("SERVING_OPERATOR_KEY"))}


@app.post("/api/v1/deployments/{deployment_id}/activate", status_code=202)
def activate_deployment(deployment_id: int, operator_key: str = Header(default="", alias="X-Serving-Operator-Key"),
                        db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    key = os.getenv("SERVING_OPERATOR_KEY", "")
    if not key or not secrets.compare_digest(key.encode(), operator_key.encode()):
        raise HTTPException(status_code=403, detail="Serving operator authorization required")
    if not (serving.SA / "token").exists():
        raise HTTPException(status_code=503, detail="Kubernetes activation is unavailable")
    if not serving.try_transaction_lock(db):
        raise HTTPException(status_code=409, detail="Serving pool is busy")
    pool = serving.state(db)
    if not pool or pool.phase in serving.TRANSITION:
        raise HTTPException(status_code=409, detail="An activation is already pending")
    result = (db.query(Deployment, RegisteredModel, Experiment)
              .join(RegisteredModel, Deployment.model_id == RegisteredModel.id)
              .join(Experiment, RegisteredModel.experiment_id == Experiment.id)
              .filter(Deployment.id == deployment_id).first())
    if not result:
        raise HTTPException(status_code=404, detail="Deployment not found")
    dep, model, experiment = result
    if dep.user_id != current_user.id or any(
            resource.user_id not in (None, current_user.id) for resource in (model, experiment)):
        raise HTTPException(status_code=403, detail="Activation requires ownership of the deployment and its model")
    if not experiment.run_id or experiment.status not in (None, "completed"):
        raise HTTPException(status_code=422, detail="Deployment has no completed MLflow model")
    pool.target_run = experiment.run_id
    pool.phase = "queued"
    pool.ready_replicas = 0
    pool.message = None
    db.commit()
    return {"phase": "queued", "target_run": experiment.run_id}


@app.delete("/api/v1/deployments/{deployment_id}")
def delete_deployment(deployment_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    if deployment_id.isdigit():
        dep = db.query(Deployment).filter(Deployment.id == int(deployment_id)).first()
    else:
        dep = db.query(Deployment).filter(Deployment.name == deployment_id).first()
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")
    check_resource_ownership(dep, current_user)
    delete_deployment_internal(dep, db)
    db.commit()
    return {"success": True, "message": f"Deployment {deployment_id} deleted successfully"}

@app.delete("/api/v1/deployments")
def clear_deployments(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    deployments = db.query(Deployment).filter((Deployment.user_id == current_user.id) | (Deployment.user_id.is_(None))).all()
    count = len(deployments)
    for dep in deployments:
        delete_deployment_internal(dep, db)
    db.commit()
    return {"success": True, "message": f"Successfully cleared {count} deployments", "count": count}

from ml_utils import download_dataset

@app.get("/api/v1/deployments/{deployment_name}/schema")
def get_deployment_schema(deployment_name: str, db: Session = Depends(get_db)):
    dep = db.query(Deployment).filter(Deployment.name == deployment_name).first()
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")
        
    model_record = db.query(RegisteredModel).filter(RegisteredModel.id == dep.model_id).first()
    exp = db.query(Experiment).filter(Experiment.id == model_record.experiment_id).first()
    
    try:
        import mlflow
        explicit_schema = mlflow.artifacts.load_dict(f"runs:/{exp.run_id}/explicit_schema.json")
        return {
            "deployment_id": dep.id,
            "model_name": model_record.name,
            "model_version": model_record.version,
            "target_column": explicit_schema.get("target_column"),
            "features": explicit_schema.get("features"),
            "encoded_columns": explicit_schema.get("encoded_columns")
        }
    except Exception:
        raise HTTPException(status_code=404, detail="Schema not found for this deployment.")

# Prediction – forward through the selected native or gateway strategy
import os as _os
import urllib.error as _urllib_error

GATEWAY_URL = _os.environ.get("GATEWAY_URL", "http://inference-gateway:8080")


@app.post("/api/v1/predict/{deployment_name}")
def predict(
    deployment_name: str,
    req: PredictionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    dep = db.query(Deployment).filter(Deployment.name == deployment_name).first()
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")
    if dep.user_id is not None and dep.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to access this deployment")

    model_record = db.query(RegisteredModel).filter(RegisteredModel.id == dep.model_id).first()
    if not model_record:
        raise HTTPException(status_code=404, detail="Model record not found")
    exp = db.query(Experiment).filter(Experiment.id == model_record.experiment_id).first()
    if not exp or not exp.run_id:
        raise HTTPException(status_code=404, detail="Experiment run not found")

    if not serving.try_transaction_lock(db, shared=True):
        raise HTTPException(status_code=503, detail="Model activation in progress")
    pool = serving.state(db)
    if not pool or pool.phase not in serving.AVAILABLE:
        raise HTTPException(status_code=503, detail="Serving pool is unavailable during activation or rollback")
    active_run = pool.active_run
    if exp.run_id != active_run:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Deployment '{deployment_name}' requires model run '{exp.run_id}', "
                f"but inference replicas are serving '{active_run}'. "
                f"Routing to mismatched model run is rejected."
            ),
        )

    # Validate feature payload integrity
    if not isinstance(req.features, dict) or len(req.features) == 0:
        raise HTTPException(
            status_code=422,
            detail="Features payload must be a non-empty key-value dictionary.",
        )
    dangerous_keys = {"__proto__", "constructor", "prototype"}
    if any(k in dangerous_keys for k in req.features.keys()):
        raise HTTPException(status_code=422, detail="Invalid feature name provided.")

    # Forward predictions through the active strategy while preserving model-run validation.
    payload = json.dumps({"features": req.features}).encode("utf-8")
    target_url, strategy = routing_config.get_target_url()

    try:
        gw_req = urllib.request.Request(
            target_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "X-Model-Run-ID": exp.run_id,
                "X-Routing-Strategy": strategy,
            },
        )
        with urllib.request.urlopen(gw_req, timeout=15.0) as resp:
            gw_body = json.loads(resp.read().decode())
    except _urllib_error.HTTPError as he:
        # Propagate upstream HTTP errors faithfully
        try:
            detail = json.loads(he.read().decode()).get("detail", str(he))
        except Exception:
            detail = str(he)
        raise HTTPException(status_code=he.code, detail=detail)
    except _urllib_error.URLError as ue:
        raise HTTPException(status_code=502, detail=f"Gateway unreachable: {ue.reason}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gateway request failed: {exc}")

    # Separate routing metadata from model output, preserving all replica response attributes
    if gw_body.get("model_run_id") != active_run:
        raise HTTPException(status_code=502, detail="Inference replica returned an unexpected model identity")
    gateway_meta = gw_body.pop("gateway_meta", None)

    return {
        "prediction": gw_body.get("prediction"),
        "deployment": deployment_name,
        "model_run_id": active_run,
        "replica_id": gw_body.get("replica_id"),
        "request_id": gw_body.get("request_id"),
        "latency_ms": gw_body.get("latency_ms"),
        "gateway_meta": gateway_meta,
    }

# ==============================================================================
# Inference Monitoring & Telemetry Proxy Endpoints
# ==============================================================================
import json
import urllib.request
from pydantic import BaseModel
from inference_telemetry import TITANIC_SAMPLE_RUN, telemetry_aggregator

class TestTrafficRequest(BaseModel):
    count: int = 5
    strategy: Optional[str] = None
    traffic_type: Optional[str] = "test"

class RoutingStrategyRequest(BaseModel):
    strategy: Optional[str] = None
    wrr_weights: Optional[List[int]] = None
    adaptive_weights: Optional[Dict[str, float]] = None

@app.get("/api/v1/inference-monitoring/routing-strategy")
def get_routing_strategy(current_user: User = Depends(get_current_user)):
    return routing_config.to_dict()

@app.put("/api/v1/inference-monitoring/routing-strategy")
def set_routing_strategy(req: RoutingStrategyRequest, current_user: User = Depends(get_current_user)):
    try:
        if req.strategy is not None:
            routing_config.set_strategy(req.strategy)
        if req.wrr_weights is not None:
            routing_config.set_wrr_weights(req.wrr_weights)
        if req.adaptive_weights is not None:
            routing_config.set_adaptive_weights(req.adaptive_weights)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return routing_config.to_dict()

@app.get("/api/v1/inference-monitoring/telemetry")
def get_inference_telemetry(
    w_lat: float = 0.40,
    w_req: float = 0.30,
    w_cpu: float = 0.20,
    w_err: float = 0.10,
    current_user: User = Depends(get_current_user)
):
    """
    Returns real telemetry from all inference replicas, Kubernetes Metrics Server,
    and Prometheus. Exposes data safely to the frontend without exposing cluster internals.
    """
    weights = {"lat": w_lat, "req": w_req, "cpu": w_cpu, "err": w_err}
    return telemetry_aggregator.get_telemetry_snapshot(weights)

@app.post("/api/v1/inference-monitoring/test-traffic")
def trigger_test_traffic(
    req: TestTrafficRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Sends actual test prediction requests through selected routing strategy,
    allowing live verification of request routing across replicas.
    """
    if not serving.try_transaction_lock(db, shared=True):
        raise HTTPException(status_code=503, detail="Model activation in progress")
    pool = serving.state(db)
    if not pool or pool.phase not in serving.AVAILABLE:
        raise HTTPException(status_code=503, detail="Serving pool is unavailable during activation or rollback")
    if pool.active_run != TITANIC_SAMPLE_RUN:
        raise HTTPException(status_code=422, detail="Dashboard sample traffic requires the Titanic model. Use Predict for this model.")
    results = telemetry_aggregator.send_test_traffic(
        count=req.count,
        strategy_override=req.strategy,
        traffic_type=req.traffic_type or "test"
    )
    return {
        "success": True,
        "count": len(results),
        "requests": results
    }


@app.get("/api/v1/inference-monitoring/prometheus/status")
def get_prometheus_status(current_user: User = Depends(get_current_user)):
    """
    Returns Prometheus scrape health and active targets status for complementary display.
    """
    try:
        req = urllib.request.Request("http://prometheus:9090/api/v1/targets")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode())
            return {"status": "connected", "targets": data.get("data", {}).get("activeTargets", [])}
    except Exception as e:
        return {"status": "unavailable", "error": str(e), "targets": []}


# Dashboard-controlled Locust runs. Locust runs in the backend container and
# calls the authenticated prediction route on localhost, preserving the active
# backend/gateway routing path.
from pydantic import Field as _PydanticField
import threading as _threading


class LocustRunRequest(BaseModel):
    deployment_name: str
    users: int = _PydanticField(default=5, ge=1, le=50)
    target_rps: float = _PydanticField(default=1.0, gt=0, le=50)
    duration_seconds: int = _PydanticField(default=10, ge=1, le=300)
    request_limit: int = _PydanticField(default=50, ge=1, le=10000)


_locust_state_lock = _threading.Lock()
_locust_process = None
_locust_log_handle = None
_locust_run_state = None


def _locust_run_snapshot():
    global _locust_log_handle
    if _locust_run_state is None:
        return {"status": "idle", "run": None}

    process = _locust_process
    status = "running" if process is not None and process.poll() is None else "completed"
    if process is not None and process.poll() not in (None, 0) and _locust_run_state.get("stop_reason") not in ("request_limit", "manual_stop"):
        status = "failed"
    metrics = {}
    metrics_path = _locust_run_state.get("metrics_path")
    if metrics_path:
        try:
            with open(metrics_path, "r", encoding="utf-8") as metrics_file:
                metrics = json.load(metrics_file)
        except (OSError, ValueError):
            pass
    if status != "running" and _locust_log_handle is not None:
        _locust_log_handle.close()
        _locust_log_handle = None
    return {"status": status, "run": {**_locust_run_state["public"], "metrics": metrics}}


def _watch_locust_request_limit(process, metrics_path, request_limit, run_id):
    import json as _json
    import time as _time

    while process.poll() is None:
        try:
            with open(metrics_path, "r", encoding="utf-8") as metrics_file:
                metrics = _json.load(metrics_file)
            if metrics.get("sent", 0) >= request_limit:
                if _locust_run_state and _locust_run_state["public"]["run_id"] == run_id:
                    _locust_run_state["stop_reason"] = "request_limit"
                # Let Locust finish its own runner.quit() after the final response
                # before sending SIGTERM to its headless CLI process.
                _time.sleep(0.5)
                if process.poll() is None:
                    process.terminate()
                return
        except (OSError, ValueError):
            pass
        _time.sleep(0.1)


@app.post("/api/v1/inference-monitoring/locust/start")
def start_dashboard_locust_run(
    req: LocustRunRequest,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    global _locust_process, _locust_log_handle, _locust_run_state
    import os as _os
    import subprocess as _subprocess
    import sys as _sys
    import tempfile as _tempfile

    dep = db.query(Deployment).filter(Deployment.name == req.deployment_name).first()
    if not dep:
        raise HTTPException(status_code=404, detail="Deployment not found")
    if dep.user_id is not None and dep.user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Not authorized to access this deployment")
    model_record = db.query(RegisteredModel).filter(RegisteredModel.id == dep.model_id).first()
    exp = db.query(Experiment).filter(Experiment.id == model_record.experiment_id).first() if model_record else None
    pool = serving.state(db)
    if not pool or pool.phase not in serving.AVAILABLE or not exp or exp.run_id != pool.active_run:
        raise HTTPException(status_code=400, detail="Deployment model run does not match the inference replicas")

    with _locust_state_lock:
        if _locust_process is not None and _locust_process.poll() is None:
            raise HTTPException(status_code=409, detail="A Locust run is already active")

        run_id = str(uuid.uuid4())
        metrics_path = _os.path.join(_tempfile.gettempdir(), f"locust-{run_id}.json")
        log_path = _os.path.join(_tempfile.gettempdir(), f"locust-{run_id}.log")
        public = {
            "run_id": run_id,
            "deployment_name": req.deployment_name,
            "users": req.users,
            "target_rps": req.target_rps,
            "duration_seconds": req.duration_seconds,
            "request_limit": req.request_limit,
            "routing_strategy": routing_config.get_strategy(),
            "started_at": datetime.utcnow().isoformat() + "Z",
        }
        env = _os.environ.copy()
        env.update({
            "TARGET_HOST": "http://127.0.0.1:8000",
            "DEPLOYMENT_NAME": req.deployment_name,
            "LOCUST_API_TOKEN": token,
            "LOCUST_TARGET_RPS": str(req.target_rps),
            "LOCUST_REQUEST_LIMIT": str(req.request_limit),
            "LOCUST_METRICS_PATH": metrics_path,
            "LOCUST_ROUTING_STRATEGY": routing_config.get_strategy(),
        })
        try:
            _locust_log_handle = open(log_path, "w", encoding="utf-8")
            _locust_process = _subprocess.Popen(
                [
                    _sys.executable, "-m", "locust",
                    "-f", _os.path.join(_os.path.dirname(__file__), "locustfile.py"),
                    "--headless",
                    "--host", "http://127.0.0.1:8000",
                    "--users", str(req.users),
                    "--spawn-rate", str(req.users),
                    "--run-time", f"{req.duration_seconds}s",
                    "--stop-timeout", "5",
                ],
                cwd=_os.path.dirname(__file__),
                env=env,
                stdout=_locust_log_handle,
                stderr=_subprocess.STDOUT,
            )
        except OSError as exc:
            if _locust_log_handle is not None:
                _locust_log_handle.close()
                _locust_log_handle = None
            _locust_process = None
            raise HTTPException(status_code=503, detail=f"Could not start Locust: {exc}")
        _locust_run_state = {
            "public": public,
            "owner_id": current_user.id,
            "metrics_path": metrics_path,
            "log_path": log_path,
        }
        _threading.Thread(
            target=_watch_locust_request_limit,
            args=(_locust_process, metrics_path, req.request_limit, run_id),
            daemon=True,
        ).start()

    return _locust_run_snapshot()


@app.get("/api/v1/inference-monitoring/locust/deployments")
def get_locust_deployments(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    pool = serving.state(db)
    if not pool or pool.phase not in serving.AVAILABLE:
        return []
    deployments = (db.query(Deployment.name)
                   .join(RegisteredModel, Deployment.model_id == RegisteredModel.id)
                   .join(Experiment, RegisteredModel.experiment_id == Experiment.id)
                   .filter(Deployment.status == "active", Experiment.run_id == pool.active_run,
                           (Deployment.user_id == current_user.id) | Deployment.user_id.is_(None)))
    return [{"name": row.name} for row in deployments.all()]


@app.get("/api/v1/inference-monitoring/locust/status")
def get_dashboard_locust_status(current_user: User = Depends(get_current_user)):
    if _locust_run_state is not None and _locust_run_state.get("owner_id") != current_user.id:
        return {"status": "idle", "run": None}
    return _locust_run_snapshot()


@app.post("/api/v1/inference-monitoring/locust/stop")
def stop_dashboard_locust_run(current_user: User = Depends(get_current_user)):
    global _locust_process
    import subprocess as _subprocess

    with _locust_state_lock:
        if _locust_run_state is not None and _locust_run_state.get("owner_id") != current_user.id:
            raise HTTPException(status_code=403, detail="Not authorized to stop this Locust run")
        if _locust_process is None or _locust_process.poll() is not None:
            return _locust_run_snapshot()
        if _locust_run_state is not None:
            _locust_run_state["stop_reason"] = "manual_stop"
        _locust_process.terminate()
        try:
            _locust_process.wait(timeout=5)
        except _subprocess.TimeoutExpired:
            _locust_process.kill()
            _locust_process.wait(timeout=2)
    return _locust_run_snapshot()

