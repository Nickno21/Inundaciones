import os
import sys
import json
import time
import math
import asyncio
import datetime
import typing
import warnings
import numpy as np
import pandas as pd
import scipy.stats as stats
import scipy.signal as signal
from scipy.fft import fft, ifft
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
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")

engine = create_async_engine(DB_URL, echo=False)
SessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
Base = declarative_base()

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

class PredictionResult(Base):
    __tablename__ = "prediction_results"
    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=datetime.datetime.utcnow)
    risk_score = Column(Float, nullable=False)
    model_version = Column(String, nullable=False)
    confidence_interval_lower = Column(Float, nullable=False)
    confidence_interval_upper = Column(Float, nullable=False)
    anomaly_flag = Column(Boolean, default=False)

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

class ComplexFeatureExtractor:
    def __init__(self, window_sizes=[3, 6, 12, 24, 48, 72, 168]):
        self.window_sizes = window_sizes
        self.scalers = {}
        self.pca = PCA(n_components=0.95)
        self.ica = FastICA(n_components=5, random_state=42)
        self.power_transformer = PowerTransformer(method='yeo-johnson')

    def apply_fourier_transform(self, series):
        fft_vals = fft(series.to_numpy())
        return np.abs(fft_vals)

    def calculate_wavelet_energy(self, series, widths=np.arange(1, 31)):
        cwtmatr = signal.cwt(series, signal.ricker, widths)
        return np.sum(np.abs(cwtmatr)**2, axis=0)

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
        if 'timestamp' in df_proc.columns:
            df_proc = self.extract_time_features(df_proc)
            df_proc.drop(columns=['timestamp'], inplace=True)

        df_proc = self.create_rolling_features(df_proc, target_columns)

        for col in target_columns:
            df_proc[f'{col}_fft'] = self.apply_fourier_transform(df_proc[col])
            df_proc[f'{col}_wavelet'] = self.calculate_wavelet_energy(df_proc[col])
            df_proc[f'{col}_log'] = np.log1p(np.maximum(df_proc[col], 0))

        interaction_cols = []
        for i in range(len(target_columns)):
            for j in range(i+1, len(target_columns)):
                col1, col2 = target_columns[i], target_columns[j]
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

class AdvancedTreeEnsemble:
    def __init__(self):
        self.xgb_model = xgb.XGBRegressor(n_estimators=2000, learning_rate=0.01, max_depth=10, subsample=0.8, colsample_bytree=0.8, tree_method='hist')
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
            model = xgb.XGBRegressor(**param, tree_method='hist')
            scores = cross_val_score(model, X, y, cv=3, scoring='neg_mean_squared_error')
            return scores.mean()

        self.optuna_study = optuna.create_study(direction='maximize')
        self.optuna_study.optimize(objective, n_trials=20)
        best_params = self.optuna_study.best_params
        self.tree_ensemble.xgb_model = xgb.XGBRegressor(**best_params, tree_method='hist')

    def generate_synthetic_data(self, samples=100000):
        t = np.arange(samples)
        lluvia = np.clip(np.sin(t * 2 * np.pi / 168) * 50 + np.random.normal(0, 20, samples), 0, 300)
        lluvia[np.random.rand(samples) > 0.9] += np.random.uniform(50, 200, size=np.sum(np.random.rand(samples) > 0.9))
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
        df, y_raw = self.generate_synthetic_data(10000)
        target_cols = df.columns.tolist()
        df_features = self.fe.transform(df, target_cols, is_train=True)

        X_scaled = self.scaler_X.fit_transform(df_features)
        y_scaled = self.scaler_y.fit_transform(y_raw.reshape(-1, 1)).flatten()

        X_seq = self.create_sequences(X_scaled, self.seq_length)
        y_seq = y_scaled[self.seq_length:]

        self.optimize_hyperparameters(X_scaled[:-self.seq_length], y_seq)
        self.tree_ensemble.fit(X_scaled[:-self.seq_length], y_seq)
        self.dl_ensemble.fit_all(X_seq, y_seq)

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

        weights = {'tree': 0.4, 'transformer': 0.2, 'lstm': 0.2, 'tcn': 0.1, 'tf_hybrid': 0.1}
        final_pred_scaled = (tree_pred * weights['tree'] +
                             dl_preds['transformer'][0] * weights['transformer'] +
                             dl_preds['lstm'][0] * weights['lstm'] +
                             dl_preds['tcn'][0] * weights['tcn'] +
                             dl_preds['tf_hybrid'][0] * weights['tf_hybrid'])

        final_pred = self.scaler_y.inverse_transform([[final_pred_scaled]])[0][0]
        std_dev = np.std([tree_pred, dl_preds['transformer'][0], dl_preds['lstm'][0], dl_preds['tcn'][0], dl_preds['tf_hybrid'][0]])
        std_dev_unscaled = std_dev * (self.scaler_y.data_max_[0] - self.scaler_y.data_min_[0])

        return {
            'risk_score': float(final_pred),
            'ci_lower': float(final_pred - 1.96 * std_dev_unscaled),
            'ci_upper': float(final_pred + 1.96 * std_dev_unscaled),
            'anomaly': bool(anomaly),
            'details': {k: float(v[0]) for k, v in dl_preds.items()}
        }

brain = OmniMasterBrain()
app = FastAPI(title="Core AI Flood Engine", version="9.9.9")
redis_client = None

@app.on_event("startup")
async def startup_event():
    global redis_client
    redis_client = redis.from_url(REDIS_URL, decode_responses=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, brain.full_training_pipeline)
    await redis_client.set("ai_status", "ONLINE_AND_TRAINED")

@app.on_event("shutdown")
async def shutdown_event():
    await redis_client.close()
    await engine.dispose()

async def get_db():
    async with SessionLocal() as session:
        yield session

@app.post("/ingest", response_model=dict)
async def ingest_telemetry(data: TelemetryInput, db: AsyncSession = Depends(get_db)):
    db_item = FloodTelemetry(**data.dict())
    db.add(db_item)
    await db.commit()

    await redis_client.lpush("telemetry_buffer", json.dumps(data.dict()))
    await redis_client.ltrim("telemetry_buffer", 0, 999)

    buffer_data = await redis_client.lrange("telemetry_buffer", 0, 99)
    if len(buffer_data) >= 24:
        df_raw = pd.DataFrame([json.loads(x) for x in buffer_data][::-1])
        prediction = brain.predict(df_raw)

        pred_record = PredictionResult(
            risk_score=prediction['risk_score'],
            model_version="OmniBrain-v1",
            confidence_interval_lower=prediction['ci_lower'],
            confidence_interval_upper=prediction['ci_upper'],
            anomaly_flag=prediction['anomaly']
        )
        db.add(pred_record)
        await db.commit()

        await redis_client.set("latest_risk", prediction['risk_score'])
        if prediction['risk_score'] > 800:
            await redis_client.set("global_alert_state", "CRITICAL", ex=3600)

        return {"status": "success", "prediction": prediction}
    return {"status": "buffered", "count": len(buffer_data)}

@app.get("/status")
async def status():
    st = await redis_client.get("ai_status")
    risk = await redis_client.get("latest_risk")
    alert = await redis_client.get("global_alert_state")
    return {"ai_engine": st, "current_risk_score": risk, "alert_level": alert}

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000, workers=4, limit_concurrency=1000)