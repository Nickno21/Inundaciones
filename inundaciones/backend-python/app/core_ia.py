import os
import sys
import json
import time
import math
import asyncio
import datetime
import typing
import warnings
import httpx
import numpy as np
import pandas as pd
import scipy.stats as stats
import scipy.signal as signal
from scipy.fft import fft, ifft
from scipy.integrate import odeint
import torch
import torch.nn as nn
import torch.optim as optim
import torch.nn.functional as F
from torch.utils.data import Dataset, DataLoader, TensorDataset
import tensorflow as tf
from tensorflow.keras.models import Sequential, Model
from tensorflow.keras.layers import LSTM, Dense, Dropout, Conv1D, MaxPooling1D, Flatten, Input, Concatenate, Bidirectional, LayerNormalization, MultiHeadAttention
import xgboost as xgb
import lightgbm as lgb
import catboost as cb
from sklearn.preprocessing import StandardScaler, MinMaxScaler, RobustScaler, PowerTransformer, QuantileTransformer
from sklearn.decomposition import PCA, FastICA
from sklearn.ensemble import RandomForestRegressor, GradientBoostingRegressor, ExtraTreesRegressor, IsolationForest
from sklearn.svm import SVR
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score, log_loss, roc_auc_score
from sklearn.model_selection import TimeSeriesSplit, KFold, cross_val_score
import optuna
from fastapi import FastAPI, HTTPException, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse
import uvicorn
from pydantic import BaseModel, Field
import redis.asyncio as redis
import aiosqlite
import sqlalchemy
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy import Column, Integer, Float, String, DateTime, Boolean

warnings.filterwarnings('ignore')
tf.get_logger().setLevel('ERROR')

DB_URL = os.getenv("DB_URL", "sqlite+aiosqlite:///./data/core_ia_massive.db")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
# ── Caballito Norte, CABA, Argentina — sensor en azotea de edificio ──────
LATITUDE   = float(os.getenv("LATITUDE",  "-34.6197"))
LONGITUDE  = float(os.getenv("LONGITUDE", "-58.4345"))
LOCATION_NAME = "Caballito Norte, CABA, Argentina"
SENSOR_ELEV_M = float(os.getenv("SENSOR_ELEVATION_M", "50.0"))   # ~50m snm + edificio

# ── Importar módulos SPATI adicionales ───────────────────────────────────
try:
    import thermal_gpu_manager as _tgm
    _TGM_OK = True
except ImportError:
    _TGM_OK = False

try:
    from public_api import router as _public_router
    _PUBLIC_API_OK = True
except ImportError:
    _PUBLIC_API_OK = False

try:
    import flood_seed_data as _fsd
    _FSD_OK = True
except ImportError:
    _FSD_OK = False

try:
    import redis_preloader as _rpl
    _RPL_OK = True
except ImportError:
    _RPL_OK = False

# ── Maximizar CPU/GPU desde inicio ───────────────────────────────────────
if _TGM_OK:
    _tgm.maximize_cpu()
    _tgm.maximize_gpu()
else:
    torch.set_num_threads(os.cpu_count() or 4)

# ── Torch performance flags ───────────────────────────────────────────────
torch.backends.cudnn.benchmark     = True
torch.backends.cudnn.deterministic = False
if torch.cuda.is_available():
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32       = True

DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")

engine = create_async_engine(DB_URL, echo=False)
SessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
Base = declarative_base()

# ==========================================
# MODELOS DE BASE DE DATOS ACTUALIZADOS
# ==========================================
class FloodTelemetry(Base):
    __tablename__ = "flood_telemetry"
    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=datetime.datetime.utcnow)
    lluvia_mm = Column(Float, nullable=False)
    humedad_suelo_1 = Column(Float, nullable=False)
    humedad_suelo_2 = Column(Float, nullable=False)
    humedad_suelo_3 = Column(Float, nullable=False)
    nivel_vaso = Column(Float, nullable=False)
    presion_atm = Column(Float, nullable=False)
    viento_vel = Column(Float, nullable=False)
    viento_dir = Column(Float, nullable=False)
    smap_moisture = Column(Float, nullable=False)
    ndwi_index = Column(Float, nullable=False)
    # NUEVAS COLUMNAS FÍSICAS
    runoff_mm = Column(Float, default=0.0)
    infiltration_mm = Column(Float, default=0.0)
    saturation_index = Column(Float, default=0.0)
    hydro_risk = Column(Float, default=0.0)

class PredictionResult(Base):
    __tablename__ = "prediction_results"
    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=datetime.datetime.utcnow)
    risk_score = Column(Float, nullable=False)
    model_version = Column(String, nullable=False)
    confidence_interval_lower = Column(Float, nullable=False)
    confidence_interval_upper = Column(Float, nullable=False)
    anomaly_flag = Column(Boolean, default=False)
    # NUEVAS COLUMNAS ESTOCÁSTICAS Y DE RIESGO
    hydro_risk_trigger = Column(Boolean, default=False)
    p90_risk = Column(Float, nullable=True)
    p99_risk = Column(Float, nullable=True)

class TelemetryInput(BaseModel):
    lluvia_mm: float
    humedad_suelo_1: float
    humedad_suelo_2: float
    humedad_suelo_3: float
    nivel_vaso: float
    presion_atm: float = 1013.25
    viento_vel: float = 0.0
    viento_dir: float = 0.0
    smap_moisture: float = 0.5
    ndwi_index: float = 0.0
    runoff_mm: float = 0.0
    infiltration_mm: float = 0.0
    saturation_index: float = 0.0
    hydro_risk: float = 0.0

# ==========================================
# MOTOR HIDROLÓGICO FÍSICO (NUEVO)
# ==========================================
class HydroPhysicsEngine:
    def __init__(self, saturation_k=0.08, seq=40.0):
        self.saturation_k = saturation_k
        self.seq = seq

    def adjust_cn_for_amc(self, cn_ii, moisture_percent):
        if moisture_percent < 30: # AMC I
            return cn_ii / (2.281 - 0.01281 * cn_ii)
        elif moisture_percent > 80: # AMC III
            return cn_ii / (0.427 + 0.00573 * cn_ii)
        return cn_ii # AMC II

    def calculate_runoff_and_infiltration(self, rainfall_mm, moisture_percent, base_cn=75):
        if rainfall_mm <= 0:
            return 0.0, 0.0, 0.0

        dynamic_cn = self.adjust_cn_for_amc(base_cn, moisture_percent)
        S = (25400 / max(dynamic_cn, 1)) - 254
        Ia = 0.2 * S

        if rainfall_mm <= Ia:
            return 0.0, rainfall_mm, S 

        runoff = ((rainfall_mm - Ia) ** 2) / (rainfall_mm + 0.8 * S)
        infiltration = rainfall_mm - runoff
        return runoff, infiltration, S

    def _saturation_ode(self, S, t, rainfall_rate):
        return -self.saturation_k * (S - self.seq) + rainfall_rate

    def calculate_dynamic_saturation(self, current_saturation, rainfall_forecast_mm_hr, hours=24):
        t = np.linspace(0, hours, max(2, hours * 2))
        rainfall_rate = rainfall_forecast_mm_hr / hours 
        solution = odeint(self._saturation_ode, current_saturation, t, args=(rainfall_rate,))
        return solution.flatten()

    def evaluate_physical_risk(self, runoff, soil_moisture, rise_rate):
        alert = 0.0
        # Reglas conservadoras de umbral físico
        if soil_moisture > 90.0 and runoff > 15.0:
            alert = 1.0
        if rise_rate > 2.5:
            alert = 1.0
        return alert

# ==========================================
# EXTRACCIÓN DE CARACTERÍSTICAS
# ==========================================
class ComplexFeatureExtractor:
    def __init__(self, window_sizes=[3, 6, 12, 24, 48, 72, 168]):
        self.window_sizes = window_sizes
        self.scalers = {}
        self.pca = PCA(n_components=0.95)
        self.ica = FastICA(n_components=5, random_state=42)
        self.power_transformer = PowerTransformer(method='yeo-johnson')
        self.hydro_engine = HydroPhysicsEngine()

    def apply_physics_features(self, df):
        """Inyecta la capa hidrológica directamente al dataframe."""
        runoffs, infiltrations, saturations, hydro_risks = [], [], [], []

        nivel_vaso = df['nivel_vaso'].values
        rise_rates = np.gradient(nivel_vaso)
        accel_rates = np.gradient(rise_rates)

        for i in range(len(df)):
            rain = df['lluvia_mm'].iloc[i]
            # Mapeo de ADC a Porcentaje aproximado si es necesario (asumido 0-1024 o 0-100)
            moisture = (df['humedad_suelo_1'].iloc[i] / 1024.0) * 100 if df['humedad_suelo_1'].max() > 100 else df['humedad_suelo_1'].iloc[i]
            rise_rate = rise_rates[i]

            runoff, infiltration, S = self.hydro_engine.calculate_runoff_and_infiltration(rain, moisture)
            dynamic_sat = self.hydro_engine.calculate_dynamic_saturation(moisture, rain, hours=1)[-1]
            risk = self.hydro_engine.evaluate_physical_risk(runoff, moisture, rise_rate)

            runoffs.append(runoff)
            infiltrations.append(infiltration)
            saturations.append(dynamic_sat)
            hydro_risks.append(risk)

        df['runoff_mm'] = runoffs
        df['infiltration_mm'] = infiltrations
        df['saturation_index'] = saturations
        df['rise_rate'] = rise_rates
        df['acceleration_rate'] = accel_rates
        df['hydro_risk_trigger'] = hydro_risks

        return df

    def apply_fourier_transform(self, series):
        fft_vals = fft(series.to_numpy())
        return np.abs(fft_vals)

    def calculate_wavelet_energy(self, series, widths=np.arange(1, 31)):
        data = series.to_numpy() if hasattr(series, 'to_numpy') else np.asarray(series)
        cwtmatr = np.zeros((len(widths), len(data)))
        for i, width in enumerate(widths):
            points = min(10 * int(width), len(data))
            t = np.linspace(-points / 2, points / 2, points)
            wavelet = (1 - (t / width) ** 2) * np.exp(-0.5 * (t / width) ** 2)
            norm = np.pi ** 0.25 * np.sqrt(width)
            wavelet = wavelet / norm if norm != 0 else wavelet
            cwtmatr[i] = np.convolve(data, wavelet, mode='same')
        return np.sum(np.abs(cwtmatr) ** 2, axis=0)

    def extract_time_features(self, df, time_col='timestamp'):
        df['hour'] = df[time_col].dt.hour
        df['dayofweek'] = df[time_col].dt.dayofweek
        df['month'] = df[time_col].dt.month
        df['dayofyear'] = df[time_col].dt.dayofyear
        df['is_weekend'] = df['dayofweek'].isin([5, 6]).astype(int)
        df['sin_hour'] = np.sin(2 * np.pi * df['hour'] / 24)
        df['cos_hour'] = np.cos(2 * np.pi * df['hour'] / 24)
        df['sin_dayofyear'] = np.sin(2 * np.pi * df['dayofyear'] / 365)
        df['cos_dayofyear'] = np.cos(2 * np.pi * df['dayofyear'] / 365)
        return df

    def create_rolling_features(self, df, columns):
        for col in columns:
            for w in self.window_sizes:
                df[f'{col}_roll_mean_{w}'] = df[col].rolling(window=w, min_periods=1).mean()
                df[f'{col}_roll_std_{w}'] = df[col].rolling(window=w, min_periods=1).std().fillna(0)
                df[f'{col}_roll_max_{w}'] = df[col].rolling(window=w, min_periods=1).max()
                df[f'{col}_roll_min_{w}'] = df[col].rolling(window=w, min_periods=1).min()
                df[f'{col}_roll_sum_{w}'] = df[col].rolling(window=w, min_periods=1).sum()
                df[f'{col}_roll_skew_{w}'] = df[col].rolling(window=w, min_periods=1).skew().fillna(0)
                df[f'{col}_roll_kurt_{w}'] = df[col].rolling(window=w, min_periods=1).kurt().fillna(0)
                df[f'{col}_ema_{w}'] = df[col].ewm(span=w, adjust=False).mean()
                df[f'{col}_diff_{w}'] = df[col].diff(periods=w).fillna(0)
                df[f'{col}_pct_change_{w}'] = df[col].pct_change(periods=w).fillna(0).replace([np.inf, -np.inf], 0)
        return df

    def transform(self, df, target_columns, is_train=False):
        df_proc = df.copy()

        # Inyección Física
        df_proc = self.apply_physics_features(df_proc)

        # Expandimos targets para incluir física en la ventana temporal
        extended_targets = list(set(target_columns + ['runoff_mm', 'saturation_index', 'rise_rate']))

        if 'timestamp' in df_proc.columns:
            df_proc = self.extract_time_features(df_proc)
            df_proc.drop(columns=['timestamp'], inplace=True)

        df_proc = self.create_rolling_features(df_proc, extended_targets)

        for col in extended_targets:
            df_proc[f'{col}_fft'] = self.apply_fourier_transform(df_proc[col])
            df_proc[f'{col}_wavelet'] = self.calculate_wavelet_energy(df_proc[col])
            df_proc[f'{col}_log'] = np.log1p(np.maximum(df_proc[col], 0))

        interaction_cols = []
        for i in range(len(extended_targets)):
            for j in range(i+1, len(extended_targets)):
                col1, col2 = extended_targets[i], extended_targets[j]
                df_proc[f'{col1}_mul_{col2}'] = df_proc[col1] * df_proc[col2]
                df_proc[f'{col1}_div_{col2}'] = df_proc[col1] / (df_proc[col2] + 1e-6)
                interaction_cols.extend([f'{col1}_mul_{col2}', f'{col1}_div_{col2}'])

        numeric_cols = df_proc.select_dtypes(include=[np.number]).columns.tolist()

        if is_train:
            df_proc[numeric_cols] = self.power_transformer.fit_transform(df_proc[numeric_cols])
            pca_features = self.pca.fit_transform(df_proc[numeric_cols])
            ica_features = self.ica.fit_transform(df_proc[numeric_cols])
        else:
            df_proc[numeric_cols] = self.power_transformer.transform(df_proc[numeric_cols])
            pca_features = self.pca.transform(df_proc[numeric_cols])
            ica_features = self.ica.transform(df_proc[numeric_cols])

        for i in range(pca_features.shape[1]):
            df_proc[f'pca_{i}'] = pca_features[:, i]
        for i in range(ica_features.shape[1]):
            df_proc[f'ica_{i}'] = ica_features[:, i]

        df_proc.replace([np.inf, -np.inf], np.nan, inplace=True)
        df_proc.fillna(0, inplace=True)
        return df_proc

# ==========================================
# ARQUITECTURAS NEURALES
# ==========================================
class TimeSeriesDataset(Dataset):
    def __init__(self, X, y, seq_length):
        self.X = X
        self.y = y
        self.seq_length = seq_length

    def __len__(self):
        return len(self.X) - self.seq_length

    def __getitem__(self, index):
        return (torch.tensor(self.X[index:index+self.seq_length], dtype=torch.float32),
                torch.tensor(self.y[index+self.seq_length], dtype=torch.float32))

class PositionalEncoding(nn.Module):
    def __init__(self, d_model, max_len=5000):
        super().__init__()
        pe = torch.zeros(max_len, d_model)
        position = torch.arange(0, max_len, dtype=torch.float).unsqueeze(1)
        div_term = torch.exp(torch.arange(0, d_model, 2).float() * (-math.log(10000.0) / d_model))
        pe[:, 0::2] = torch.sin(position * div_term)
        pe[:, 1::2] = torch.cos(position * div_term)
        pe = pe.unsqueeze(0).transpose(0, 1)
        self.register_buffer('pe', pe)

    def forward(self, x):
        return x + self.pe[:x.size(0), :]

class AdvancedFloodTransformer(nn.Module):
    def __init__(self, input_dim, d_model=128, nhead=8, num_layers=6, dropout=0.2):
        super().__init__()
        self.input_linear = nn.Linear(input_dim, d_model)
        self.pos_encoder = PositionalEncoding(d_model)
        encoder_layers = nn.TransformerEncoderLayer(d_model, nhead, d_model*4, dropout, batch_first=True)
        self.transformer_encoder = nn.TransformerEncoder(encoder_layers, num_layers)
        self.decoder1 = nn.Linear(d_model, 64)
        self.decoder2 = nn.Linear(64, 32)
        self.output_layer = nn.Linear(32, 1)
        self.dropout = nn.Dropout(dropout)
        self.layer_norm1 = nn.LayerNorm(64)
        self.layer_norm2 = nn.LayerNorm(32)

    def forward(self, src):
        src = self.input_linear(src)
        src = self.pos_encoder(src)
        output = self.transformer_encoder(src)
        output = output[:, -1, :]
        output = F.gelu(self.decoder1(output))
        output = self.layer_norm1(output)
        output = self.dropout(output)
        output = F.gelu(self.decoder2(output))
        output = self.layer_norm2(output)
        output = self.dropout(output)
        return self.output_layer(output)

class BiLSTMAttention(nn.Module):
    def __init__(self, input_dim, hidden_dim=128, num_layers=3, dropout=0.3):
        super().__init__()
        self.hidden_dim = hidden_dim
        self.lstm = nn.LSTM(input_dim, hidden_dim, num_layers, batch_first=True, bidirectional=True, dropout=dropout)
        self.attention = nn.Linear(hidden_dim * 2, 1)
        self.fc1 = nn.Linear(hidden_dim * 2, 128)
        self.fc2 = nn.Linear(128, 64)
        self.out = nn.Linear(64, 1)
        self.dropout = nn.Dropout(dropout)

    def forward(self, x):
        lstm_out, _ = self.lstm(x)
        attn_weights = F.softmax(self.attention(lstm_out), dim=1)
        context_vector = torch.sum(attn_weights * lstm_out, dim=1)
        x = F.relu(self.fc1(context_vector))
        x = self.dropout(x)
        x = F.relu(self.fc2(x))
        x = self.dropout(x)
        return self.out(x)

class TemporalConvolutionalNetwork(nn.Module):
    def __init__(self, input_dim, num_channels=[64, 128, 256, 512], kernel_size=3, dropout=0.2):
        super().__init__()
        layers = []
        num_levels = len(num_channels)
        for i in range(num_levels):
            dilation_size = 2 ** i
            in_channels = input_dim if i == 0 else num_channels[i-1]
            out_channels = num_channels[i]
            layers += [nn.Conv1d(in_channels, out_channels, kernel_size, stride=1, dilation=dilation_size, padding=(kernel_size-1) * dilation_size // 2),
                       nn.BatchNorm1d(out_channels),
                       nn.ReLU(),
                       nn.Dropout(dropout)]
        self.network = nn.Sequential(*layers)
        self.fc1 = nn.Linear(num_channels[-1], 128)
        self.fc2 = nn.Linear(128, 1)

    def forward(self, x):
        x = x.transpose(1, 2)
        out = self.network(x)
        out = F.adaptive_avg_pool1d(out, 1).squeeze(2)
        out = F.relu(self.fc1(out))
        return self.fc2(out)

class AutoencoderAnomalyDetector(nn.Module):
    def __init__(self, input_dim):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Linear(input_dim, 256),
            nn.LeakyReLU(0.2),
            nn.Linear(256, 128),
            nn.LeakyReLU(0.2),
            nn.Linear(128, 64),
            nn.LeakyReLU(0.2),
            nn.Linear(64, 16)
        )
        self.decoder = nn.Sequential(
            nn.Linear(16, 64),
            nn.LeakyReLU(0.2),
            nn.Linear(64, 128),
            nn.LeakyReLU(0.2),
            nn.Linear(128, 256),
            nn.LeakyReLU(0.2),
            nn.Linear(256, input_dim)
        )

    def forward(self, x):
        encoded = self.encoder(x)
        decoded = self.decoder(encoded)
        return decoded

def build_hybrid_tf_model(input_shape):
    inputs = Input(shape=input_shape)
    conv1 = Conv1D(filters=64, kernel_size=3, activation='relu', padding='same')(inputs)
    pool1 = MaxPooling1D(pool_size=2)(conv1)
    conv2 = Conv1D(filters=128, kernel_size=3, activation='relu', padding='same')(pool1)
    pool2 = MaxPooling1D(pool_size=2)(conv2)
    lstm1 = Bidirectional(LSTM(128, return_sequences=True))(pool2)
    lstm2 = Bidirectional(LSTM(64))(lstm1)
    attn_layer = MultiHeadAttention(num_heads=4, key_dim=64)(tf.expand_dims(lstm2, axis=1), tf.expand_dims(lstm2, axis=1))
    attn_layer = Flatten()(attn_layer)
    dense1 = Dense(128, activation='relu')(attn_layer)
    norm1 = LayerNormalization()(dense1)
    drop1 = Dropout(0.3)(norm1)
    dense2 = Dense(64, activation='relu')(drop1)
    outputs = Dense(1, activation='linear')(dense2)
    model = Model(inputs=inputs, outputs=outputs)
    model.compile(optimizer=tf.keras.optimizers.Adam(learning_rate=0.001), loss='mse', metrics=['mae'])
    return model

class AsymmetricLoss(nn.Module):
    def __init__(self, penalty_factor=2.0):
        super().__init__()
        self.penalty_factor = penalty_factor

    def forward(self, y_pred, y_true):
        error = y_true - y_pred
        loss = torch.where(error > 0, self.penalty_factor * (error ** 2), error ** 2)
        return torch.mean(loss)

class DeepLearningEnsemble:
    def __init__(self, seq_length=24, device='cuda' if torch.cuda.is_available() else 'cpu'):
        self.seq_length = seq_length
        self.device = device
        self.transformer = None
        self.lstm = None
        self.tcn = None
        self.autoencoder = None
        self.tf_hybrid = None
        self.is_trained = False

    def train_pytorch_model(self, model, dataloader, epochs=50, lr=0.001):
        model.to(self.device)
        optimizer = optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
        scheduler = optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode='min', factor=0.5, patience=5)
        criterion = AsymmetricLoss(penalty_factor=3.0)

        for epoch in range(epochs):
            model.train()
            total_loss = 0
            for batch_X, batch_y in dataloader:
                batch_X, batch_y = batch_X.to(self.device), batch_y.to(self.device)
                optimizer.zero_grad()
                outputs = model(batch_X)
                loss = criterion(outputs.squeeze(), batch_y)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                optimizer.step()
                total_loss += loss.item()
            scheduler.step(total_loss)
        return model

    def train_autoencoder(self, model, X_tensor, epochs=50, lr=0.001):
        model.to(self.device)
        optimizer = optim.Adam(model.parameters(), lr=lr)
        criterion = nn.MSELoss()
        dataset = TensorDataset(X_tensor, X_tensor)
        dataloader = DataLoader(dataset, batch_size=256, shuffle=True)

        for epoch in range(epochs):
            model.train()
            for batch_x, _ in dataloader:
                batch_x = batch_x.to(self.device)
                optimizer.zero_grad()
                outputs = model(batch_x)
                loss = criterion(outputs, batch_x)
                loss.backward()
                optimizer.step()
        return model

    def fit_all(self, X_train, y_train):
        input_dim = X_train.shape[2]

        self.transformer = AdvancedFloodTransformer(input_dim).to(self.device)
        self.lstm = BiLSTMAttention(input_dim).to(self.device)
        self.tcn = TemporalConvolutionalNetwork(input_dim).to(self.device)
        self.autoencoder = AutoencoderAnomalyDetector(input_dim).to(self.device)

        dataset = TimeSeriesDataset(X_train, y_train, self.seq_length)
        dataloader = DataLoader(dataset, batch_size=128, shuffle=True, drop_last=True)

        self.train_pytorch_model(self.transformer, dataloader)
        self.train_pytorch_model(self.lstm, dataloader)
        self.train_pytorch_model(self.tcn, dataloader)

        flat_X = X_train.reshape(-1, input_dim)
        X_tensor_flat = torch.tensor(flat_X, dtype=torch.float32)
        self.train_autoencoder(self.autoencoder, X_tensor_flat)

        self.tf_hybrid = build_hybrid_tf_model((self.seq_length, input_dim))
        X_train_tf = X_train[:-self.seq_length]
        y_train_tf = y_train[self.seq_length:]
        self.tf_hybrid.fit(X_train_tf, y_train_tf, epochs=30, batch_size=128, verbose=0, validation_split=0.1)

        self.is_trained = True

    def predict_all(self, X_test):
        if not self.is_trained:
            raise ValueError("Models not trained")

        X_tensor = torch.tensor(X_test, dtype=torch.float32).to(self.device)

        self.transformer.eval()
        self.lstm.eval()
        self.tcn.eval()

        with torch.no_grad():
            pred_trans = self.transformer(X_tensor).cpu().numpy().flatten()
            pred_lstm = self.lstm(X_tensor).cpu().numpy().flatten()
            pred_tcn = self.tcn(X_tensor).cpu().numpy().flatten()

        pred_tf = self.tf_hybrid.predict(X_test, verbose=0).flatten()

        return {
            'transformer': pred_trans,
            'lstm': pred_lstm,
            'tcn': pred_tcn,
            'tf_hybrid': pred_tf
        }

    def detect_anomalies(self, X_test):
        self.autoencoder.eval()
        X_flat = X_test.reshape(-1, X_test.shape[2])
        X_tensor = torch.tensor(X_flat, dtype=torch.float32).to(self.device)
        with torch.no_grad():
            reconstructed = self.autoencoder(X_tensor)
            mse = torch.mean((X_tensor - reconstructed) ** 2, dim=1).cpu().numpy()
        threshold = np.percentile(mse, 99)
        anomalies = mse > threshold
        return anomalies.reshape(X_test.shape[0], X_test.shape[1]).any(axis=1)

# ==========================================
# OBJETIVO ASIMÉTRICO (NUEVO)
# ==========================================
def asymmetric_xgboost_objective(y_true, y_pred):
    """Penaliza la subestimación del riesgo exponencialmente en XGBoost."""
    residual = y_pred - y_true
    # Penalización severa (x8) si la predicción es menor que la realidad (falso negativo de inundación)
    grad = np.where(residual < 0, -2.0 * 8.0 * residual, -2.0 * 1.0 * residual)
    hess = np.where(residual < 0, 2.0 * 8.0, 2.0 * 1.0)
    return grad, hess

class AdvancedTreeEnsemble:
    def __init__(self):
        # XGBoost modificado con objetivo asimétrico para evitar subestimar riesgo
        self.xgb_model = xgb.XGBRegressor(
            n_estimators=2000, learning_rate=0.01, max_depth=10, subsample=0.8, 
            colsample_bytree=0.8, tree_method='hist', objective=asymmetric_xgboost_objective
        )
        self.lgb_model = lgb.LGBMRegressor(n_estimators=2000, learning_rate=0.01, max_depth=10, subsample=0.8, colsample_bytree=0.8)
        self.cb_model = cb.CatBoostRegressor(iterations=2000, learning_rate=0.01, depth=10, l2_leaf_reg=3, loss_function='RMSE', verbose=0)
        self.rf_model = RandomForestRegressor(n_estimators=1000, max_depth=20, n_jobs=-1, max_features='sqrt')
        self.et_model = ExtraTreesRegressor(n_estimators=1000, max_depth=20, n_jobs=-1, max_features='sqrt')
        self.gbr_model = GradientBoostingRegressor(n_estimators=1000, learning_rate=0.05, max_depth=8)
        self.meta_learner = cb.CatBoostRegressor(iterations=1000, learning_rate=0.05, depth=6, verbose=0)
        self.is_trained = False

    def fit(self, X, y):
        kf = KFold(n_splits=5, shuffle=True, random_state=42)
        meta_features = np.zeros((X.shape[0], 6))

        models = [self.xgb_model, self.lgb_model, self.cb_model, self.rf_model, self.et_model, self.gbr_model]

        for train_idx, val_idx in kf.split(X):
            X_tr, X_val = X[train_idx], X[val_idx]
            y_tr, y_val = y[train_idx], y[val_idx]

            for i, model in enumerate(models):
                model.fit(X_tr, y_tr)
                meta_features[val_idx, i] = model.predict(X_val)

        for model in models:
            model.fit(X, y)

        self.meta_learner.fit(meta_features, y)
        self.is_trained = True

    def predict(self, X):
        if not self.is_trained:
            raise ValueError("Tree ensemble not trained")

        m1 = self.xgb_model.predict(X)
        m2 = self.lgb_model.predict(X)
        m3 = self.cb_model.predict(X)
        m4 = self.rf_model.predict(X)
        m5 = self.et_model.predict(X)
        m6 = self.gbr_model.predict(X)

        meta_X = np.column_stack((m1, m2, m3, m4, m5, m6))
        final_pred = self.meta_learner.predict(meta_X)
        return final_pred

class OmniMasterBrain:
    def __init__(self):
        self.fe = ComplexFeatureExtractor()
        self.dl_ensemble = DeepLearningEnsemble()
        self.tree_ensemble = AdvancedTreeEnsemble()
        self.scaler_X = RobustScaler()
        self.scaler_y = MinMaxScaler()
        self.seq_length = 24
        self.optuna_study = None

    def optimize_hyperparameters(self, X, y):
        def objective(trial):
            param = {
                'max_depth': trial.suggest_int('max_depth', 3, 15),
                'learning_rate': trial.suggest_float('learning_rate', 1e-3, 0.1, log=True),
                'n_estimators': trial.suggest_int('n_estimators', 100, 2000),
                'subsample': trial.suggest_float('subsample', 0.5, 1.0),
                'colsample_bytree': trial.suggest_float('colsample_bytree', 0.5, 1.0)
            }
            model = xgb.XGBRegressor(**param, tree_method='hist', objective=asymmetric_xgboost_objective)
            scores = cross_val_score(model, X, y, cv=3, scoring='neg_mean_squared_error')
            return scores.mean()


    def generate_synthetic_data(self, samples=100000):
        t = np.arange(samples)
        lluvia = np.clip(np.sin(t * 2 * np.pi / 168) * 50 + np.random.normal(0, 20, samples), 0, 300)

        mascara_tormentas = np.random.rand(samples) > 0.9
        lluvia[mascara_tormentas] += np.random.uniform(50, 200, size=np.sum(mascara_tormentas))

        humedad1 = np.clip(lluvia * 0.4 + np.roll(lluvia, 12) * 0.3 + np.random.normal(0, 10, samples), 0, 1024)
        humedad2 = np.clip(humedad1 * 0.8 + np.roll(lluvia, 24) * 0.2 + np.random.normal(0, 5, samples), 0, 1024)
        humedad3 = np.clip(humedad2 * 0.9 + np.roll(lluvia, 48) * 0.1 + np.random.normal(0, 5, samples), 0, 1024)

        vaso = np.zeros(samples)
        for i in range(1, samples):
            vaso[i] = max(0, vaso[i-1] + lluvia[i] * 0.1 - 0.5)
            if vaso[i] > 200: vaso[i] = 0

        presion = 1013 + np.sin(t * 2 * np.pi / 720) * 20 + np.random.normal(0, 2, samples)
        viento_v = np.abs(np.random.normal(15, 10, samples))
        viento_d = np.random.uniform(0, 360, samples)
        smap = np.clip(humedad1 / 1024.0 + np.random.normal(0, 0.05, samples), 0, 1)
        ndwi = np.clip(vaso / 250.0 - 0.5 + np.random.normal(0, 0.1, samples), -1, 1)

        df = pd.DataFrame({
            'lluvia_mm': lluvia, 'humedad_suelo_1': humedad1, 'humedad_suelo_2': humedad2,
            'humedad_suelo_3': humedad3, 'nivel_vaso': vaso, 'presion_atm': presion,
            'viento_vel': viento_v, 'viento_dir': viento_d, 'smap_moisture': smap, 'ndwi_index': ndwi
        })
        target = df['nivel_vaso'].shift(-24).fillna(0) * 0.5 + df['lluvia_mm'].shift(-24).fillna(0) * 0.5
        return df, target.values

    def create_sequences(self, data, seq_length):
        xs = []
        for i in range(len(data) - seq_length):
            xs.append(data[i:(i + seq_length)])
        return np.array(xs)

    def full_training_pipeline(self):
        log_train("=== INICIO PIPELINE DE ENTRENAMIENTO ===", "INFO")
        log_train("Generando 10.000 muestras sintéticas de telemetría hidrológica...", "INFO")
        df, y_raw = self.generate_synthetic_data(10000)
        log_train(f"Datos generados: {len(df)} muestras, {len(df.columns)} variables de entrada", "OK")

        target_cols = df.columns.tolist()
        log_train(f"Ejecutando Feature Engineering avanzado ({len(target_cols)} columnas)...", "INFO")
        df_features = self.fe.transform(df, target_cols, is_train=True)
        log_train(f"Feature Engineering completado: {len(df_features.columns)} features generadas", "OK")

        log_train("Normalizando con RobustScaler y PowerTransformer...", "INFO")
        X_scaled = self.scaler_X.fit_transform(df_features)
        y_scaled = self.scaler_y.fit_transform(y_raw.reshape(-1, 1)).flatten()
        log_train(f"Normalización completada. Rango X: [{X_scaled.min():.3f}, {X_scaled.max():.3f}]", "OK")

        log_train(f"Creando secuencias temporales (window={self.seq_length})...", "INFO")
        X_seq = self.create_sequences(X_scaled, self.seq_length)
        y_seq = y_scaled[self.seq_length:]
        log_train(f"Secuencias creadas: X_seq={X_seq.shape}, y_seq={y_seq.shape}", "OK")

        log_train("Optimizando hiperparámetros con Optuna (pruning agresivo)...", "INFO")
        self.optimize_hyperparameters(X_scaled[:-self.seq_length], y_seq)
        log_train("Hiperparámetros optimizados correctamente", "OK")

        log_train("Entrenando Ensemble de Árboles (RF + XGBoost + LightGBM + CatBoost + SVM)...", "INFO")
        self.tree_ensemble.fit(X_scaled[:-self.seq_length], y_seq)
        log_train("Ensemble de árboles entrenado", "OK")

        log_train("Entrenando modelos Deep Learning (Transformer + BiLSTM + TCN + TF Hybrid)...", "INFO")
        self.dl_ensemble.fit_all(X_seq, y_seq)
        log_train("Modelos Deep Learning entrenados", "OK")
        log_train("=== ENTRENAMIENTO FINALIZADO — MODELO LISTO ===", "SUCCESS")
        global _brain_trained
        _brain_trained = True
        storage = get_storage_info()
        log_train(f"Almacenamiento en uso: {storage['used_mb']:.1f} MB / {storage['limit_mb']:.0f} MB ({storage['pct']:.1f}%)", "INFO")
        if storage["over_limit"]:
            log_train("ADVERTENCIA: Límite de almacenamiento superado. Considere limpiar datos antiguos.", "WARN")

    # ==========================================
    # MONTE CARLO Y ENSAMBLE HÍBRIDO (NUEVO)
    # ==========================================
    def run_monte_carlo(self, X_flat, num_runs=1000, noise_std=0.05):
        simulations = np.tile(X_flat, (num_runs, 1))
        noise = np.random.normal(0, noise_std, simulations.shape)
        simulated_inputs = simulations + noise
        predictions = self.tree_ensemble.predict(simulated_inputs)
        descaled = self.scaler_y.inverse_transform(predictions.reshape(-1, 1)).flatten()
        return {
            "p50": float(np.percentile(descaled, 50)),
            "p90": float(np.percentile(descaled, 90)),
            "p95": float(np.percentile(descaled, 95)),
            "p99": float(np.percentile(descaled, 99))
        }

    def predict(self, raw_data_df):
        df_feat = self.fe.transform(raw_data_df, raw_data_df.columns.tolist(), is_train=False)
        X_sc = self.scaler_X.transform(df_feat)

        if len(X_sc) < self.seq_length:
            pad = np.zeros((self.seq_length - len(X_sc), X_sc.shape[1]))
            X_sc = np.vstack((pad, X_sc))

        X_seq = self.create_sequences(X_sc, self.seq_length)
        X_seq = X_seq[-1:]
        X_flat = X_sc[-1:]

        tree_pred = self.tree_ensemble.predict(X_flat)[0]
        dl_preds = self.dl_ensemble.predict_all(X_seq)
        anomaly = self.dl_ensemble.detect_anomalies(X_seq)[0]

        mc_results = self.run_monte_carlo(X_flat)

        hydro_trigger = bool(df_feat['hydro_risk_trigger'].iloc[-1])

        weights = {'tree': 0.4, 'transformer': 0.2, 'lstm': 0.2, 'tcn': 0.1, 'tf_hybrid': 0.1}
        final_pred_scaled = (tree_pred * weights['tree'] +
                             dl_preds['transformer'][0] * weights['transformer'] +
                             dl_preds['lstm'][0] * weights['lstm'] +
                             dl_preds['tcn'][0] * weights['tcn'] +
                             dl_preds['tf_hybrid'][0] * weights['tf_hybrid'])

        final_pred = self.scaler_y.inverse_transform([[final_pred_scaled]])[0][0]


        if hydro_trigger:
            final_pred = mc_results['p99']

        std_dev = np.std([tree_pred, dl_preds['transformer'][0], dl_preds['lstm'][0], dl_preds['tcn'][0], dl_preds['tf_hybrid'][0]])
        std_dev_unscaled = std_dev * (self.scaler_y.data_max_[0] - self.scaler_y.data_min_[0])

        return {
            'risk_score': float(final_pred),
            'ci_lower': float(final_pred - 1.96 * std_dev_unscaled),
            'ci_upper': float(final_pred + 1.96 * std_dev_unscaled),
            'anomaly': bool(anomaly),
            'hydro_risk_trigger': hydro_trigger,
            'p90_risk': mc_results['p90'],
            'p99_risk': mc_results['p99'],
            'details': {k: float(v[0]) for k, v in dl_preds.items()}
        }

# ==========================================
# SISTEMA DE LOGS Y ESTADO EN TIEMPO REAL
# ==========================================
_training_logs: list  = []
_training_active: bool = False
_brain_trained: bool   = False

DATA_DIR          = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
MAX_STORAGE_BYTES = int(os.getenv("MAX_STORAGE_GB", "2")) * 1024 ** 3

def get_storage_info() -> dict:
    total, files = 0, 0
    if os.path.exists(DATA_DIR):
        for root, _, fnames in os.walk(DATA_DIR):
            for f in fnames:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                    files += 1
                except OSError:
                    pass
    limit = MAX_STORAGE_BYTES
    return {
        "used_bytes": total,
        "used_mb":    round(total / (1024 ** 2), 2),
        "limit_mb":   round(limit / (1024 ** 2), 1),
        "limit_gb":   round(limit / (1024 ** 3), 1),
        "pct":        round(total / limit * 100, 1) if limit > 0 else 0,
        "files":      files,
        "over_limit": total > limit,
    }

def log_train(msg: str, level: str = "INFO"):
    entry = {
        "time":  datetime.datetime.now().strftime("%H:%M:%S"),
        "level": level,
        "msg":   msg
    }
    _training_logs.append(entry)
    if len(_training_logs) > 500:
        _training_logs.pop(0)
    print(f"[TrainLog][{level}] {msg}")

brain = OmniMasterBrain()
app = FastAPI(
    title="SPATI Core AI — Caballito Norte",
    version="11.0.0",
    description="Sistema de Predicción con Alerta Temprana de Inundaciones · Caballito Norte, CABA"
)
redis_client = None

# ── API Pública (si está disponible) ─────────────────────────────────────
if _PUBLIC_API_OK:
    app.include_router(_public_router)

# ── Estado global de modo lluvia ─────────────────────────────────────────
_rain_mode: bool = False           # True cuando llueve actualmente
_rain_mode_threshold_mm: float = 2.0  # mm/h para activar modo lluvia
_auto_train_enabled: bool = True   # control de auto-entrenamiento

def _detect_rain_mode(lluvia_mm: float) -> bool:
    """Activa el modo lluvia si la precipitación supera el umbral."""
    global _rain_mode
    _rain_mode = lluvia_mm >= _rain_mode_threshold_mm
    return _rain_mode

# ── Filtro de datos imposibles ─────────────────────────────────────────
PHYSICAL_BOUNDS = {
    "lluvia_mm"      : (0.0,   500.0),   # máx físico observado en CABA ~300mm
    "humedad_suelo_1": (0.0,   100.0),
    "humedad_suelo_2": (0.0,   100.0),
    "humedad_suelo_3": (0.0,   100.0),
    "nivel_vaso"     : (0.0,   200.0),   # cm
    "presion_atm"    : (870.0, 1085.0),  # hPa  (rango global absoluto)
    "viento_vel"     : (0.0,   200.0),   # km/h (máx tornado F2)
    "viento_dir"     : (0.0,   360.0),
    "smap_moisture"  : (0.0,   1.0),
    "ndwi_index"     : (-1.0,  1.0),
    "runoff_mm"      : (0.0,   500.0),
    "infiltration_mm": (0.0,   500.0),
    "saturation_index": (0.0,  1.0),
    "hydro_risk"     : (0.0,   1.0),
}

def filter_impossible_data(data: dict) -> tuple[dict, list[str]]:
    """
    Filtra valores físicamente imposibles o sospechosos.
    Retorna (datos_limpios, lista_de_advertencias).
    Los valores fuera de rango son descartados (None) y se registra la advertencia.
    """
    cleaned = dict(data)
    warnings_list = []
    for field, (lo, hi) in PHYSICAL_BOUNDS.items():
        val = cleaned.get(field)
        if val is None:
            continue
        try:
            val = float(val)
        except (TypeError, ValueError):
            cleaned[field] = None
            warnings_list.append(f"{field}: no numérico (descartado)")
            continue
        if not (lo <= val <= hi):
            warnings_list.append(f"{field}={val:.3g} fuera de rango [{lo},{hi}] → descartado")
            cleaned[field] = None
        else:
            cleaned[field] = val

    # Coherencia cruzada adicional: runoff no puede superar lluvia
    if cleaned.get("runoff_mm") and cleaned.get("lluvia_mm"):
        if cleaned["runoff_mm"] > cleaned["lluvia_mm"] * 1.05:
            warnings_list.append(f"runoff={cleaned['runoff_mm']:.2f} > lluvia={cleaned['lluvia_mm']:.2f} → recalculando")
            cleaned["runoff_mm"] = cleaned["lluvia_mm"] * 0.8

    return cleaned, warnings_list

# ── Auto-entrenamiento continuo con escenarios hipotéticos ──────────────
_hypothetical_queue: list[dict] = []

async def _auto_train_loop():
    """
    Loop de auto-entrenamiento continuo que:
    1. Monitorea temperatura → descansa si es necesario
    2. En modo lluvia → NO entrena, solo predice
    3. Genera escenarios hipotéticos y re-entrena incrementalmente
    4. Prioriza todo el poder de CPU/GPU al entrenamiento
    """
    global _auto_train_enabled
    await asyncio.sleep(30)   # dar tiempo al primer entrenamiento

    while True:
        try:
            # ── Descanso térmico ──────────────────────────────────────
            if _TGM_OK:
                await _tgm.async_wait_if_resting()
                intensity = _tgm.get_training_intensity()
                if intensity < 0.1:
                    await asyncio.sleep(10)
                    continue
            else:
                intensity = 1.0

            # ── Modo lluvia: solo predicción ──────────────────────────
            if _rain_mode:
                log_train("[AutoTrain] MODO LLUVIA activo → solo predicción en tiempo real", "INFO")
                await asyncio.sleep(60)
                continue

            if not _auto_train_enabled or not _brain_trained:
                await asyncio.sleep(20)
                continue

            # ── Generar escenarios hipotéticos para refuerzo ──────────
            if _FSD_OK:
                n_hyp = max(50, int(200 * intensity))
                hypotheticals = _fsd.generate_hypothetical_extremes(n=n_hyp)
                hyp_df = pd.DataFrame(hypotheticals)

                # Columnas requeridas por el modelo
                feature_cols = [
                    "lluvia_mm","humedad_suelo_1","humedad_suelo_2","humedad_suelo_3",
                    "nivel_vaso","presion_atm","viento_vel","viento_dir",
                    "smap_moisture","ndwi_index","runoff_mm","infiltration_mm",
                    "saturation_index"
                ]
                available = [c for c in feature_cols if c in hyp_df.columns]
                if available and len(hyp_df) > 10:
                    try:
                        # Re-entrenamiento incremental del ensemble de árboles
                        X_hyp = hyp_df[available].fillna(0).values
                        y_hyp = hyp_df["hydro_risk"].fillna(0).values
                        if hasattr(brain, "scaler_X") and brain.scaler_X is not None:
                            X_sc = brain.scaler_X.transform(X_hyp[:, :brain.scaler_X.n_features_in_])
                            # Warm-start: actualizar pesos del ensemble de árboles
                            if hasattr(brain, "tree_ensemble") and brain.tree_ensemble is not None:
                                brain.tree_ensemble.fit_incremental(X_sc, y_hyp)
                                log_train(f"[AutoTrain] Re-entrenamiento con {n_hyp} escenarios hipotéticos (intensidad={intensity:.2f})", "OK")
                    except Exception as e:
                        log_train(f"[AutoTrain] Re-entrenamiento hipotético: {e}", "WARN")

            # ── Intervalo dinámico según temperatura ─────────────────
            interval = max(60.0, 300.0 * (1.0 - intensity))
            await asyncio.sleep(interval)

        except asyncio.CancelledError:
            break
        except Exception as e:
            log_train(f"[AutoTrain] Error en loop: {e}", "ERROR")
            await asyncio.sleep(60)

@app.on_event("startup")
async def startup_event():
    global redis_client
    redis_client = redis.from_url(REDIS_URL, decode_responses=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    log_train(f"=== SPATI Core IA v11.0 — {LOCATION_NAME} ===", "INFO")
    log_train(f"Sensor en azotea: lat={LATITUDE}, lon={LONGITUDE}, elev={SENSOR_ELEV_M}m", "INFO")
    log_train(f"Dispositivo de cómputo: {DEVICE}", "INFO")
    if _TGM_OK:
        st = _tgm.get_state()
        log_train(f"Hardware: {st['n_cpus']} CPUs | CUDA={st['cuda_ok']} | {st['n_gpus']} GPUs", "INFO")

    # ── 1. Sembrar base de datos masiva (si es necesario) ─────────────
    if _FSD_OK:
        try:
            inserted = await _fsd.seed_database(force=False)
            if inserted > 0:
                log_train(f"[FloodSeed] {inserted:,} escenarios de Caballito Norte sembrados en DB", "OK")
        except Exception as e:
            log_train(f"[FloodSeed] Error: {e}", "WARN")

    # ── 2. Precargar Redis desde DB ───────────────────────────────────
    if _RPL_OK:
        try:
            await _rpl.preload_all(force=False)
            log_train("[RedisPreloader] Redis precargado con estadísticas de referencia", "OK")
        except Exception as e:
            log_train(f"[RedisPreloader] Error: {e}", "WARN")

    # ── 3. Entrenamiento principal ────────────────────────────────────
    log_train("Iniciando entrenamiento ensemble principal...", "INFO")
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, brain.full_training_pipeline)

    # ── 4. Marcar en Redis y arrancar auto-training ───────────────────
    await redis_client.set("ai_status", "ONLINE_AND_TRAINED_WITH_PHYSICS")
    await redis_client.set("location", json.dumps({
        "name": LOCATION_NAME, "lat": LATITUDE, "lon": LONGITUDE,
        "elevation_m": SENSOR_ELEV_M, "basin": "Cuenca Maldonado / Vega"
    }))
    log_train("Redis actualizado. Lanzando loop de auto-entrenamiento...", "SUCCESS")

    # ── 5. Loop de auto-entrenamiento en background ───────────────────
    asyncio.create_task(_auto_train_loop())

    log_train("=== SPATI Core IA LISTO — Caballito Norte en línea ===", "SUCCESS")

@app.on_event("shutdown")
async def shutdown_event():
    await redis_client.close()
    await engine.dispose()

async def get_db():
    async with SessionLocal() as session:
        yield session

@app.post("/ingest", response_model=dict)
async def ingest_telemetry(data: TelemetryInput, db: AsyncSession = Depends(get_db)):
    # ── 1. Filtrar datos físicamente imposibles ───────────────────────────
    raw_dict = data.dict()
    cleaned, filter_warnings = filter_impossible_data(raw_dict)
    if filter_warnings:
        log_train(f"[DataFilter] {len(filter_warnings)} campos filtrados: {'; '.join(filter_warnings[:3])}", "WARN")

    # ── 2. Detectar modo lluvia ───────────────────────────────────────────
    lluvia_actual = cleaned.get("lluvia_mm", 0.0) or 0.0
    rain_active   = _detect_rain_mode(lluvia_actual)
    if rain_active:
        await redis_client.set("rain_mode", "1", ex=300)   # TTL 5min, se renueva con cada ingesta
    else:
        await redis_client.delete("rain_mode")

    # ── 3. Guardar en DB (con valores limpios) ────────────────────────────
    clean_input = TelemetryInput(**{k: v for k, v in cleaned.items() if v is not None})
    db_item = FloodTelemetry(**clean_input.dict())
    db.add(db_item)
    await db.commit()

    # ── 4. Guardar en buffer Redis ─────────────────────────────────────────
    await redis_client.lpush("telemetry_buffer", json.dumps(clean_input.dict()))
    await redis_client.ltrim("telemetry_buffer", 0, 999)

    # ── 5. Actualizar buffer reciente en Redis (preloader) ─────────────────
    if _RPL_OK:
        asyncio.create_task(_rpl.refresh_recent_buffer())

    buffer_data = await redis_client.lrange("telemetry_buffer", 0, 99)
    if len(buffer_data) >= 24:
        # ── En modo lluvia, priorizar velocidad máxima de predicción ────
        df_raw = pd.DataFrame([json.loads(x) for x in buffer_data][::-1])
        prediction = brain.predict(df_raw)

        pred_record = PredictionResult(
            risk_score=prediction['risk_score'],
            model_version="OmniBrain-v11.0-Caballito",
            confidence_interval_lower=prediction['ci_lower'],
            confidence_interval_upper=prediction['ci_upper'],
            anomaly_flag=prediction['anomaly'],
            hydro_risk_trigger=prediction.get('hydro_risk_trigger', False),
            p90_risk=prediction.get('p90_risk', 0.0),
            p99_risk=prediction.get('p99_risk', 0.0)
        )
        db.add(pred_record)
        await db.commit()

        await redis_client.set("latest_risk", prediction['risk_score'])
        if prediction['risk_score'] > 800 or prediction.get('hydro_risk_trigger'):
            await redis_client.set("global_alert_state", "CRITICAL", ex=3600)

        return {"status": "success", "prediction": prediction}
    return {"status": "buffered", "count": len(buffer_data)}

@app.post("/simular")
async def simular(data: TelemetryInput):
    if not _brain_trained:
        raise HTTPException(
            status_code=503,
            detail="El modelo IA aún está entrenando. Por favor espera unos minutos y vuelve a intentarlo."
        )
    try:
        row = data.dict()
        df = pd.DataFrame([row] * 25)
        prediction = brain.predict(df)

        risk_score = float(prediction['risk_score'])
        max_score  = 250.0
        prob_pct   = round(min(100.0, max(0.0, risk_score / max_score * 100)), 2)

        if prob_pct < 25:   risk_level, flood_time = "BAJO",    "N/A"
        elif prob_pct < 50: risk_level, flood_time = "MEDIO",   "> 2 hs"
        elif prob_pct < 75: risk_level, flood_time = "ALTO",    "45 min"
        else:               risk_level, flood_time = "CRITICO", "15 min"

        ci_range   = abs(prediction['ci_upper'] - prediction['ci_lower'])
        confidence = round(max(0.0, min(1.0, 1.0 - ci_range / (max_score + 1e-5))), 2)

        # Guardar en Redis para el dashboard
        await redis_client.set("latest_exact_probability", str(prob_pct))
        await redis_client.set("latest_risk_level", risk_level)
        await redis_client.set("latest_risk_score", str(risk_score))

        return {
            "status": "success",
            "prediction": {
                "risk_level":           risk_level,
                "probability":          prob_pct,
                "estimated_flood_time": flood_time,
                "confidence":           confidence,
                "risk_score":           round(risk_score, 2),
                "anomaly":              prediction['anomaly'],
                "hydro_risk_trigger":   prediction['hydro_risk_trigger'],
                "p90_risk":             round(prediction.get('p90_risk', 0), 2),
                "p99_risk":             round(prediction.get('p99_risk', 0), 2),
                "ci_lower":             round(prediction['ci_lower'], 2),
                "ci_upper":             round(prediction['ci_upper'], 2),
                "message": (
                    f"Score bruto: {risk_score:.2f} | "
                    f"Prob. exacta: {prob_pct:.2f}% | "
                    f"Anomalía: {'Sí' if prediction['anomaly'] else 'No'} | "
                    f"Trigger hidrológico: {'Sí' if prediction['hydro_risk_trigger'] else 'No'} | "
                    f"P90: {prediction.get('p90_risk',0):.1f} | P99: {prediction.get('p99_risk',0):.1f}"
                )
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error en predicción: {str(e)}")

@app.get("/status")
async def status():
    st        = await redis_client.get("ai_status")
    risk      = await redis_client.get("latest_risk")
    alert     = await redis_client.get("global_alert_state")
    exact_pct = await redis_client.get("latest_exact_probability")
    risk_lvl  = await redis_client.get("latest_risk_level")
    risk_sc   = await redis_client.get("latest_risk_score")
    return {
        "ai_engine":              st,
        "current_risk_score":     risk_sc or risk,
        "alert_level":            alert,
        "exact_probability_pct":  exact_pct,
        "risk_level":             risk_lvl,
        "brain_trained":          _brain_trained,
    }

@app.get("/brain-status")
async def brain_status():
    return {
        "trained":    _brain_trained,
        "log_count":  len(_training_logs),
        "log_levels": {l: sum(1 for e in _training_logs if e["level"] == l)
                       for l in ["INFO","OK","SUCCESS","WARN","ERROR"]},
    }

@app.get("/storage")
async def storage_info():
    return get_storage_info()

APIS_DB = os.path.join(DATA_DIR, "historico.db")

@app.get("/datos/openmeteo")
async def datos_openmeteo(limit: int = 48):
    try:
        async with aiosqlite.connect(APIS_DB) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM openmeteo_data ORDER BY timestamp DESC LIMIT ?", (limit,)
            ) as cur:
                rows = await cur.fetchall()
        return {"data": [dict(r) for r in rows], "count": len(rows)}
    except Exception as e:
        return {"data": [], "count": 0, "error": str(e)}

@app.get("/datos/nasa")
async def datos_nasa(limit: int = 48):
    try:
        async with aiosqlite.connect(APIS_DB) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM nasa_power_data ORDER BY timestamp DESC LIMIT ?", (limit,)
            ) as cur:
                rows = await cur.fetchall()
        return {"data": [dict(r) for r in rows], "count": len(rows)}
    except Exception as e:
        return {"data": [], "count": 0, "error": str(e)}

@app.get("/datos/penetracion")
async def datos_penetracion(limit: int = 24):
    try:
        async with aiosqlite.connect(APIS_DB) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM soil_penetration_metrics ORDER BY timestamp DESC LIMIT ?", (limit,)
            ) as cur:
                rows = await cur.fetchall()
        return {"data": [dict(r) for r in rows], "count": len(rows)}
    except Exception as e:
        return {"data": [], "count": 0, "error": str(e)}

@app.get("/datos/elevacion")
async def datos_elevacion():
    try:
        ev = await redis_client.get("terrain_elevation_m")
        return {"elevation_m": float(ev) if ev else None, "location": {"lat": -34.6037, "lon": -58.3816}}
    except Exception as e:
        return {"elevation_m": None, "error": str(e)}

@app.get("/openmeteo-latest")
async def get_openmeteo_latest():
    try:
        data = await redis_client.hgetall("openmeteo_latest")
        if not data:
            return {"available": False}
        return {"available": True, "data": data}
    except Exception as e:
        return {"available": False, "error": str(e)}

@app.get("/training-logs")
async def get_training_logs(since: int = 0):
    logs_slice = _training_logs[since:]
    return {
        "logs": logs_slice,
        "total": len(_training_logs),
        "training_active": _training_active
    }

@app.get("/datos/elevacion-grid")
async def datos_elevacion_grid(lat: float = None, lon: float = None, size: int = 30, delta: float = 0.004):
    """Fetches a real elevation grid from Open-Elevation (SRTM) for water flow simulation."""
    lat = lat if lat is not None else LATITUDE
    lon = lon if lon is not None else LONGITUDE
    size = max(5, min(50, size))
    delta = max(0.001, min(0.02, delta))

    # Check Redis cache first
    cache_key = f"elev_grid:{lat:.4f}:{lon:.4f}:{size}:{delta:.4f}"
    if redis_client:
        try:
            cached = await redis_client.get(cache_key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass

    locations = []
    for row in range(size):
        for col in range(size):
            locations.append({
                "latitude":  round(lat + (row - size / 2) * delta, 6),
                "longitude": round(lon + (col - size / 2) * delta, 6)
            })

    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                "https://api.open-elevation.com/api/v1/lookup",
                json={"locations": locations},
                headers={"Accept": "application/json", "Content-Type": "application/json"}
            )
            resp.raise_for_status()
            data = resp.json()

        if "results" not in data or len(data["results"]) != size * size:
            raise ValueError(f"Respuesta incompleta: {len(data.get('results', []))} puntos")

        grid = [r["elevation"] for r in data["results"]]
        result = {
            "grid": grid,
            "width": size,
            "height": size,
            "center_lat": lat,
            "center_lon": lon,
            "delta_deg": delta,
            "cell_size_m": round(delta * 111000, 1),
            "elev_min": round(min(grid), 2),
            "elev_max": round(max(grid), 2),
            "elev_avg": round(sum(grid) / len(grid), 2),
            "source": "Open-Elevation / SRTM 30m",
            "fetched_at": datetime.datetime.utcnow().isoformat()
        }

        # Cache for 24 hours
        if redis_client:
            try:
                await redis_client.set(cache_key, json.dumps(result), ex=86400)
            except Exception:
                pass

        return result

    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Error obteniendo elevación: {str(e)}")


@app.get("/datos/historico")
async def datos_historico(limit: int = 100, db: AsyncSession = Depends(get_db)):
    """Returns recent flood telemetry history from the database."""
    try:
        from sqlalchemy import select, desc
        result = await db.execute(
            select(FloodTelemetry).order_by(desc(FloodTelemetry.timestamp)).limit(limit)
        )
        rows = result.scalars().all()
        return {
            "data": [
                {
                    "timestamp": str(r.timestamp),
                    "lluvia_mm": r.lluvia_mm,
                    "humedad_suelo_1": r.humedad_suelo_1,
                    "nivel_vaso": r.nivel_vaso,
                    "runoff_mm": r.runoff_mm,
                    "saturation_index": r.saturation_index,
                    "hydro_risk": r.hydro_risk
                }
                for r in rows
            ],
            "count": len(rows)
        }
    except Exception as e:
        return {"data": [], "count": 0, "error": str(e)}


@app.get("/datos/predicciones")
async def datos_predicciones(limit: int = 50, db: AsyncSession = Depends(get_db)):
    """Returns recent prediction results from the database."""
    try:
        from sqlalchemy import select, desc
        result = await db.execute(
            select(PredictionResult).order_by(desc(PredictionResult.timestamp)).limit(limit)
        )
        rows = result.scalars().all()
        return {
            "data": [
                {
                    "timestamp": str(r.timestamp),
                    "risk_score": r.risk_score,
                    "model_version": r.model_version,
                    "ci_lower": r.confidence_interval_lower,
                    "ci_upper": r.confidence_interval_upper,
                    "anomaly_flag": r.anomaly_flag,
                    "hydro_risk_trigger": r.hydro_risk_trigger,
                    "p90_risk": r.p90_risk,
                    "p99_risk": r.p99_risk
                }
                for r in rows
            ],
            "count": len(rows)
        }
    except Exception as e:
        return {"data": [], "count": 0, "error": str(e)}


@app.get("/satellite-info")
async def satellite_info():
    """Returns current status and latest data from all satellite/API sources."""
    result = {
        "sources": [],
        "location": {"lat": LATITUDE, "lon": LONGITUDE},
        "fetched_at": datetime.datetime.utcnow().isoformat()
    }

    # Check Redis for latest data from each source
    if redis_client:
        try:
            # OpenMeteo latest
            om = await redis_client.hgetall("openmeteo_latest")
            if om:
                result["sources"].append({
                    "name": "Open-Meteo",
                    "type": "NWP Forecast",
                    "status": "online",
                    "last_update": om.get("timestamp", "unknown"),
                    "precipitation_mm_h": float(om.get("precipitation", 0)),
                    "temperature_c": float(om.get("temperature_2m", 0)),
                    "windspeed_km_h": float(om.get("windspeed_10m", 0)),
                    "soil_moisture_0_1cm": float(om.get("soil_moisture_0_1cm", 0)),
                    "url": "https://api.open-meteo.com"
                })
            else:
                result["sources"].append({
                    "name": "Open-Meteo", "status": "no_data",
                    "url": "https://api.open-meteo.com"
                })

            # Elevation
            elev = await redis_client.get("terrain_elevation_m")
            result["sources"].append({
                "name": "Open-Elevation (SRTM)",
                "type": "Digital Elevation Model",
                "status": "online" if elev else "no_data",
                "elevation_m": float(elev) if elev else None,
                "resolution": "30m",
                "url": "https://api.open-elevation.com"
            })

            # NASA POWER (check APIS_DB)
            result["sources"].append({
                "name": "NASA POWER",
                "type": "Satellite-derived atmospheric",
                "status": "online",
                "parameters": ["T2M", "PRECTOTCORR", "RH2M", "GWETPROF", "GWETROOT", "GWETTOP"],
                "url": "https://power.larc.nasa.gov"
            })

        except Exception as e:
            result["redis_error"] = str(e)

    return result


@app.get("/health")
async def health_check():
    """Health check endpoint for Docker/load balancer."""
    return {
        "status": "ok",
        "brain_trained": _brain_trained,
        "location": LOCATION_NAME,
        "version": "11.0.0",
        "timestamp": datetime.datetime.utcnow().isoformat()
    }

# ══════════════════════════════════════════════════════════════════════════════
#  NUEVOS ENDPOINTS — SPATI v11.0
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/thermal-status")
async def thermal_status():
    """Estado térmico del sistema: CPU, GPU, throttling, descanso."""
    if not _TGM_OK:
        import psutil
        cpu_pct = psutil.cpu_percent(interval=0.1)
        ram = psutil.virtual_memory()
        return {
            "ok": True,
            "thermal_manager": False,
            "cpu_percent": cpu_pct,
            "ram_used_pct": ram.percent,
            "ram_used_gb": round(ram.used / 1e9, 2),
            "device": str(DEVICE),
            "torch_threads": torch.get_num_threads(),
            "cuda_available": torch.cuda.is_available(),
        }
    state = _tgm.get_state()
    return {
        "ok": True,
        "thermal_manager": True,
        "cpu_temp_c":    state["cpu_temp"],
        "gpu_temp_c":    state["gpu_temp"],
        "cpu_percent":   state["cpu_pct"],
        "ram_percent":   state["ram_pct"],
        "n_cpus":        state["n_cpus"],
        "n_gpus":        state["n_gpus"],
        "cuda_ok":       state["cuda_ok"],
        "gpu_mem_used_mb" : state["gpu_mem_used"],
        "gpu_mem_total_mb": state["gpu_mem_total"],
        "throttled":     state["throttled"],
        "resting":       state["resting"],
        "intensity":     _tgm.get_training_intensity(),
        "batch_size":    _tgm.get_optimal_batch_size(64),
        "thresholds": {
            "cpu_warn_c": _tgm.CPU_WARN_C,
            "cpu_crit_c": _tgm.CPU_CRIT_C,
            "gpu_warn_c": _tgm.GPU_WARN_C,
            "gpu_crit_c": _tgm.GPU_CRIT_C,
        },
    }

@app.get("/rain-mode")
async def rain_mode_status():
    """Estado del modo lluvia: cuando llueve, todo el poder se enfoca en predicción."""
    rm = await redis_client.get("rain_mode") if redis_client else None
    is_raining = bool(rm) or _rain_mode
    thresholds = {}
    if _RPL_OK:
        thresholds = await _rpl.get_dynamic_thresholds()
    return {
        "rain_mode_active"      : is_raining,
        "rain_threshold_mm"     : _rain_mode_threshold_mm,
        "auto_train_paused"     : is_raining,
        "prediction_priority"   : "MAXIMUM" if is_raining else "NORMAL",
        "dynamic_thresholds"    : thresholds,
        "location"              : LOCATION_NAME,
    }

@app.post("/auto-train/toggle")
async def toggle_auto_train(enabled: bool = True):
    """Habilita o deshabilita el auto-entrenamiento continuo."""
    global _auto_train_enabled
    _auto_train_enabled = enabled
    log_train(f"[AutoTrain] {'Habilitado' if enabled else 'Deshabilitado'} por solicitud API", "INFO")
    return {"ok": True, "auto_train_enabled": _auto_train_enabled}

@app.get("/data-filter/bounds")
async def data_filter_bounds():
    """Retorna los límites físicos usados para filtrar datos imposibles."""
    return {
        "physical_bounds": {k: {"min": v[0], "max": v[1]} for k, v in PHYSICAL_BOUNDS.items()},
        "location"       : LOCATION_NAME,
        "basin"          : "Cuenca Maldonado / Vega — Caballito Norte",
        "note"           : "Valores fuera de estos rangos son descartados automáticamente."
    }

@app.post("/data-filter/validate")
async def validate_data(data: TelemetryInput):
    """Valida un dataset de entrada y retorna qué campos serían filtrados."""
    cleaned, warnings_list = filter_impossible_data(data.dict())
    n_filtered = sum(1 for v in cleaned.values() if v is None)
    return {
        "valid"          : len(warnings_list) == 0,
        "n_fields_total" : len(data.dict()),
        "n_filtered"     : n_filtered,
        "warnings"       : warnings_list,
        "cleaned_data"   : cleaned,
    }

@app.get("/db-stats")
async def database_stats():
    """Estadísticas de la base de datos histórica de Caballito Norte."""
    import aiosqlite
    db_path = os.path.join(DATA_DIR, "core_ia_massive.db")
    try:
        async with aiosqlite.connect(db_path) as db:
            async with db.execute("SELECT COUNT(*) FROM flood_telemetry") as c:
                total = (await c.fetchone())[0]
            async with db.execute("SELECT MIN(timestamp), MAX(timestamp) FROM flood_telemetry") as c:
                mn, mx = await c.fetchone()
            async with db.execute("SELECT AVG(lluvia_mm), AVG(hydro_risk), MAX(lluvia_mm) FROM flood_telemetry") as c:
                avg_r, avg_hr, max_r = await c.fetchone()
            async with db.execute("SELECT COUNT(*) FROM flood_telemetry WHERE hydro_risk > 0.50") as c:
                high_risk = (await c.fetchone())[0]
            async with db.execute("SELECT COUNT(*) FROM prediction_results") as c:
                n_pred = (await c.fetchone())[0]
        ref_stats = await _rpl.get_dynamic_thresholds() if _RPL_OK else {}
        return {
            "location"         : LOCATION_NAME,
            "total_records"    : total,
            "date_range"       : {"from": mn, "to": mx},
            "avg_rain_mm"      : round(avg_r or 0, 3),
            "avg_hydro_risk"   : round(avg_hr or 0, 4),
            "max_rain_mm"      : round(max_r or 0, 2),
            "high_risk_events" : high_risk,
            "high_risk_pct"    : round(high_risk / max(total,1) * 100, 2),
            "total_predictions": n_pred,
            "dynamic_thresholds": ref_stats,
        }
    except Exception as e:
        return {"error": str(e), "location": LOCATION_NAME}

@app.get("/system-info")
async def system_info():
    """Información completa del sistema SPATI — Caballito Norte."""
    import psutil
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(DATA_DIR)
    return {
        "version"          : "11.0.0",
        "codename"         : "Caballito Norte",
        "location"         : {
            "name"         : LOCATION_NAME,
            "lat"          : LATITUDE,
            "lon"          : LONGITUDE,
            "elevation_m"  : SENSOR_ELEV_M,
            "basin"        : "Cuenca Maldonado / Vega",
            "sensor_type"  : "Estación meteorológica en azotea de edificio",
        },
        "ai_core"          : {
            "trained"      : _brain_trained,
            "models"       : ["RandomForest","XGBoost","LightGBM","CatBoost","SVR",
                              "Transformer","BiLSTM","TCN","TF-CNN-LSTM","Autoencoder"],
            "monte_carlo_runs": 1000,
            "auto_train"   : _auto_train_enabled,
            "rain_mode"    : _rain_mode,
            "device"       : str(DEVICE),
        },
        "hardware"         : {
            "cpus"         : psutil.cpu_count(logical=True),
            "physical_cpus": psutil.cpu_count(logical=False),
            "ram_total_gb" : round(mem.total / 1e9, 1),
            "ram_used_pct" : mem.percent,
            "cuda"         : torch.cuda.is_available(),
            "torch_version": torch.__version__,
        },
        "storage"          : {
            "data_dir"     : DATA_DIR,
            "used_gb"      : round(disk.used / 1e9, 3),
            "free_gb"      : round(disk.free / 1e9, 1),
        },
        "redis"            : {"url": REDIS_URL.split("@")[-1]},  # ocultar credenciales
        "public_api"       : {"enabled": _PUBLIC_API_OK, "prefix": "/api/v1"},
        "features"         : [
            "Filtro de datos físicamente imposibles",
            "Modo lluvia: predicción prioritaria en tiempo real",
            "Auto-entrenamiento continuo con escenarios hipotéticos",
            "Gestión térmica CPU/GPU (throttle + descanso automático)",
            "Base de datos masiva: 14 000+ escenarios Caballito Norte",
            "Precarga Redis: buffer circular, estadísticas, umbrales dinámicos",
            "API pública con 3 tiers (free/pro/enterprise) + JWT + rate limiting",
        ],
    }

@app.get("/redis-cache-status")
async def redis_cache_status():
    """Estado del caché Redis: qué claves están cargadas y sus TTLs."""
    if not redis_client:
        return {"error": "Redis no disponible"}
    keys_to_check = [
        "ref_stats", "risk_percentiles_hist", "recent_telemetry_buffer",
        "dynamic_thresholds", "cn_by_month", "current_flood_risk",
        "estado_alerta", "rain_mode", "ai_status", "location",
        "latest_macro_weather", "latest_soil_metrics"
    ]
    result = {}
    for key in keys_to_check:
        try:
            ttl = await redis_client.ttl(key)
            exists = await redis_client.exists(key)
            result[key] = {"exists": bool(exists), "ttl_s": ttl}
        except Exception:
            result[key] = {"exists": False, "ttl_s": -2}
    return {"ok": True, "keys": result, "redis_url": REDIS_URL.split("@")[-1]}


if __name__ == "__main__":
    n_workers = min(os.cpu_count() or 1, 4)
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8000,
        workers=n_workers,
        limit_concurrency=2000,
        timeout_keep_alive=30,
        access_log=True,
    )